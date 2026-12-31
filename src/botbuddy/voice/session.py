"""原厂语音门控、整句 WAV 规划与技能交接。"""
import logging
import queue
import re
import time

from botbuddy.core.engine import execute, CleanupUnconfirmed, exclusive_interaction
from botbuddy.core.planner import HISTORY_MESSAGES, plan_audio, continue_plan
from botbuddy.core.grounding import confirmation_for
from botbuddy.voice.playback import SpeechPlayback
from botbuddy.voice.prompts import localize
from botbuddy.voice.speech_cache import SpeechCache, NETWORK_ERROR_PROMPT, prompts_for
from botbuddy.providers.errors import ProviderNetworkError
from botbuddy.core.timing import measure

logger = logging.getLogger(__name__)
INTERACTION_RECOVERY_INTERVAL = 5.0


def value_error_detail(error):
    """保留单行错误原因和抛错位置，隐藏凭据与长编码数据。"""
    frame = error.__traceback__
    while frame and frame.tb_next:
        frame = frame.tb_next
    location = f'{frame.tb_frame.f_code.co_name}:{frame.tb_lineno}' if frame else ''
    detail = ' '.join(str(error).split())
    detail = re.sub(r'(?i)(?:bearer\s+|sk-|(?:api[_-]?key|token|password|secret)["\x27]?\s*[:=]\s*["\x27]?'
                    r'|data:audio/[^,]*,)[^\s,}]+|[A-Za-z0-9+/=_-]{80,}', '[已隐藏]', detail)
    return f'{location} {detail[:320]}'


def serve(registry, context, sdk_bridge='botbuddy', *, dialect='zh', directional=False):
    """从 start 进入语音会话，管理设备预检、收音、确认、任务交接和退出恢复。"""
    from botbuddy.integrations.primebot.device import detect_device
    from botbuddy.integrations.primebot.voice_cutoff import CutoffVoiceInput, cutoff_types
    from botbuddy.voice.audio import AudioOutput
    from botbuddy.config.models import load_voice_models
    from botbuddy.config.runtime import private_runtime
    from botbuddy.integrations.primebot.robot_audio import audio_session, check_cancel, AudioError
    from botbuddy.integrations.primebot.sdk_bridge import SdkBridge

    device = detect_device()
    if device.soc_index != '0':
        raise AudioError('请在运控板（SoC 0）运行 botbuddy start。当前板未接管语音。')
    logger.info('ROBOT_VOICE %s %s', device.series, device.sku)
    llm_config, tts_config = load_voice_models(dialect)
    prompts = prompts_for(dialect)
    cutoff_types()
    context.runtime = private_runtime()
    context.runtime.mkdir(mode=0o700, parents=True, exist_ok=True)
    registry.prepare_voice(context)
    skill_context = {}
    logger.info('VOICE_OMNI %s %s', llm_config['model'], llm_config['dialect'])
    speech = SpeechCache(context.runtime / 'tts-cache', config=tts_config)
    with audio_session(context.runtime) as robot:
        def playback_checkpoint():
            """播放节点负责等待，主节点只排空事件，避免积压的反馈被误判为提前停止。"""
            check_cancel()
            context.checkpoint()
            robot.spin(seconds=0)

        microphone = CutoffVoiceInput(context.runtime, robot, directional=directional)
        playback = SpeechPlayback(speech, microphone, playback_checkpoint)
        audio_output = AudioOutput(playback.checkpoint)
        last_network_notice = None

        def speak(text, on_finished=None):
            """检查扬声器占用，分段合成并播放，只在最后一段结束后恢复接话。"""
            nonlocal last_network_notice
            if not text or not text.strip():
                return
            check_cancel()
            registry.check_resources(context, {'speaker'})
            network_notice = text == NETWORK_ERROR_PROMPT
            if network_notice and last_network_notice is not None and time.monotonic() - last_network_notice < 60:
                logger.info('NETWORK_NOTICE suppressed')
                return False
            logger.info('TTS %s', text)
            with measure('播报总耗时'):
                try:
                    completed = playback.play(audio_output, text, on_finished)
                except AudioError as error:
                    logger.error('AUDIO_ERROR %s', str(error))
                    audio_output.ensure_idle()
                    raise
                if not completed:
                    discard_task()
                    return False
            if network_notice:
                last_network_notice = time.monotonic()
            return True

        bridge = None if sdk_bridge == 'off' else SdkBridge(
            robot.node, sdk_bridge,
            available=lambda: microphone.phase in ('listening', 'waiting')
            and microphone.buffer is None and microphone.events.empty())
        history = []
        pending_plan = None
        allow_followup = False

        def discard_task():
            """丢弃待确认任务、补槽资格和设备快照，保留跨窗口的回答。"""
            nonlocal pending_plan, allow_followup
            pending_plan = None
            allow_followup = False
            skill_context.clear()

        def reset_conversation():
            """仅在处理失败或程序退出时，同时清空回答和待确认任务。"""
            discard_task()
            history.clear()

        def remember(reply):
            """每轮只保留语音占位和播出的回答，滚动保留最近三轮。"""
            if reply:
                history.extend([{'role': 'user', 'content': '（上一轮语音）'},
                                {'role': 'assistant', 'content': reply}])
                del history[:-HISTORY_MESSAGES]

        def ask(text, generation):
            """最后一段播完后给用户完整的 30 秒接话时间。"""
            if not microphone.current(generation):
                return False
            if speak(text, on_finished=lambda: microphone.listen(generation)):
                return microphone.current(generation)
            if microphone.current(generation):
                microphone.listen(generation, reset_deadline=False)
            return False

        def announce(text):
            """技能反馈播完刷新计时，任务完成前仍然丢弃录音。"""
            if not microphone.current(generation):
                return
            localized = localize(text, llm_config)
            if speak(localized):
                spoken[text] = localized
                microphone.playback_finished(generation)

        def recover_prompt(text, generation):
            """尝试播报错误提示，网络故障改用随包音频，无法播报时退回等待唤醒。"""
            try:
                try:
                    ask(text, generation)
                except ProviderNetworkError:
                    if text == NETWORK_ERROR_PROMPT:
                        raise
                    ask(NETWORK_ERROR_PROMPT, generation)
            except CleanupUnconfirmed:
                raise
            except Exception as error:
                check_cancel()
                if microphone.error:
                    raise microphone.error
                registry.check_resources(context, {'speaker'})
                audio_output.ensure_idle()
                logger.error('RECOVERY_PROMPT_FAILED %s', type(error).__name__)
                # 错误播报也可能失败；确认已停止后，等待原厂重新开放监听。
                microphone.wait_for_listening(generation)
                logger.info('VOICE_WAITING_FOR_NATIVE_LISTENING recovery')

        def checkpoint():
            """处理机器人事件、退出信号和接口健康检查，独占阶段暂停宿主语音业务。"""
            check_cancel()
            robot.spin()
            if microphone.phase == 'exclusive':
                return
            microphone.check_health()
            if microphone.error:
                raise microphone.error
            if bridge and bridge.service is not None:
                bridge.check()

        def cleanup_checkpoint():
            # 清理期间继续处理原厂订阅；不清除取消状态、不开始新任务或播报。
            """任务清理期间继续接收设备反馈，避免重复响应取消信号。"""
            robot.spin(cancellable=False)
            if microphone.phase == 'exclusive':
                return
            microphone.check_health()
            if microphone.error:
                raise microphone.error

        def release_interaction(task, generation, *, recover=False):
            # 子进程已由 execute 监督完成；独立查询设备状态后才能废弃游戏事件并交还监听。
            """确认独占技能已释放进程和设备资源，再丢弃旧事件并交还语音。"""
            resources = registry.skills[task['skill']]['actions'][task['action']]['resources']
            while True:
                check_cancel()
                try:
                    if not context.simulate:
                        skill = registry.load(task['skill'])
                        if recover:
                            skill._verify(context, recover=True)
                        else:
                            confirmed = getattr(skill, 'take_cleanup_confirmation', None)
                            if not callable(confirmed) or not confirmed():
                                skill._verify(context)
                    registry.check_resources(context, resources)
                except CleanupUnconfirmed:
                    # 旧进程/设备未释放时保持宿主存活和语音暂停，不能把清理失败当作退出 Buddy。
                    # recover 仅处理该技能记录的资源，且由 _verify 先核对旧进程身份。
                    logger.error('INTERACTION_RECOVERY_PENDING skill=%s', task['skill'])
                    recover = True
                    retry_at = time.monotonic() + INTERACTION_RECOVERY_INTERVAL
                    while time.monotonic() < retry_at:
                        check_cancel()
                        robot.spin(cancellable=False)
                        time.sleep(.02)
                else:
                    logger.info('INTERACTION_RELEASED skill=%s', task['skill'])
                    return microphone.reset_interaction(generation)

        try:
            microphone.prepare()
            with measure('播放通道预检'):
                audio_output.prepare(robot)
            microphone.start()
            if bridge:
                # 冲突在启动、每次请求和运行中检查，无需固定暂停发现。
                bridge.start()
                logger.info('SDK_BRIDGE %s', bridge.service_name)
            logger.info('VOICE_WAITING_FOR_NATIVE_LISTENING startup')
            while True:
                if bridge:
                    bridge.busy = False
                checkpoint()
                if bridge:
                    try:
                        bridge.drain(speak, microphone)
                    except ProviderNetworkError:
                        check_cancel()
                        reset_conversation()
                        ask(NETWORK_ERROR_PROMPT, microphone.generation)
                        continue
                try:
                    generation, kind, audio = microphone.events.get_nowait()
                except queue.Empty:
                    continue
                if not microphone.current(generation):
                    continue
                if kind in ('timeout', 'native_listening'):
                    discard_task()
                    if kind == 'timeout':
                        logger.info('VOICE_WAITING_FOR_NATIVE_LISTENING %s', audio or 'silence')
                    else:
                        logger.info('VOICE_WINDOW_OPEN %.1fs after KWS', max(0, microphone.deadline - time.monotonic()))
                    continue
                if bridge:
                    bridge.busy = True
                microphone.idle(generation)
                context.cancelled.clear()
                turn_started = time.monotonic()
                logger.info('VOICE_PROCESSING')
                try:
                    check_cancel()
                    with measure('WAV 直传与规划'):
                        proposal = plan_audio(audio, registry, llm_config, history, skill_context, context=context,
                                              confirming=pending_plan is not None, allow_followup=allow_followup,
                                              on_new_request=discard_task)
                    check_cancel()
                    if not microphone.current(generation):
                        continue
                    control = proposal.control
                    if control == '无有效语音':
                        logger.info('VOICE_NO_SPEECH')
                        microphone.ignore_utterance(generation)
                        continue
                    if control in {'退出助手', '退出语音助手'}:
                        break
                    allow_followup = False
                    if pending_plan is not None and control == '取消':
                        discard_task()
                        ask(prompts['cancel'], generation)
                        continue
                    confirmed = pending_plan is not None and control == '确认'
                    if confirmed:
                        proposal = pending_plan
                    pending_plan = None
                    logger.info('PLAN_READY_SECONDS %s', round(time.monotonic() - turn_started, 3))
                    executed = False
                    answers = []
                    while proposal['tasks']:
                        if not confirmed:
                            # 录音规划只有候选参数。原话字段留空，交由技能核对目标。
                            question = confirmation_for(proposal, registry, '', skill_context, dialect=dialect)
                            if question:
                                pending_plan = proposal
                                if ask(localize(question, llm_config), generation):
                                    logger.info('VOICE_CONFIRMATION_PENDING')
                                break
                        confirmed = False
                        interaction = exclusive_interaction(proposal, registry)
                        if interaction:
                            generation = microphone.suspend_interaction(generation)
                        spoken = {}
                        try:
                            with measure('任务执行与反馈'):
                                results = execute(proposal, registry, context, announce, checkpoint=checkpoint,
                                                  cleanup_checkpoint=cleanup_checkpoint)
                        except CleanupUnconfirmed as error:
                            if not interaction:
                                raise
                            generation = release_interaction(interaction, generation, recover=True)
                            raise RuntimeError('独占技能异常，资源已恢复，请重新发出指令。') from error
                        except BaseException:
                            if interaction:
                                generation = release_interaction(interaction, generation)
                            raise
                        if interaction:
                            generation = release_interaction(interaction, generation)
                        executed = True
                        check_cancel()
                        if not microphone.current(generation):
                            break
                        # 只记本轮实际播出的成功结果。进度提示、工具参数和确认问题不进入历史。
                        if any(result['status'] in ('failed', 'auth_required') for result in results.values()):
                            reset_conversation()
                            answers.clear()
                        else:
                            answers.extend(spoken[result['message']] for result in results.values()
                                           if result['status'] == 'success' and result['message'] in spoken)
                        if any(result.get('error_code') == 'network_unavailable' for result in results.values()):
                            raise ProviderNetworkError('技能网络连接失败')
                        if interaction:
                            # 整局已结束，不能让旧启动请求经模型继续安排其他技能。
                            break
                        with measure('Agent结果回传'):
                            proposal = continue_plan(proposal, results, registry)
                    if not microphone.current(generation):
                        continue
                    if answers:
                        remember(' '.join(answers))
                    if pending_plan is not None:
                        continue
                    if executed:
                        # 任务结束且资源核验通过后，以一条新提问交还宿主监听。
                        if microphone.window_expired():
                            discard_task()
                            microphone.wait_for_listening(generation)
                            logger.info('VOICE_WAITING_FOR_NATIVE_LISTENING expired')
                        else:
                            ask(prompts['next'], generation)
                    else:
                        reply = proposal['reply']
                        if ask(reply or prompts['ask'], generation) and reply:
                            remember(reply)
                            allow_followup = True
                except CleanupUnconfirmed:
                    logger.error('VOICE_CLEANUP_UNCONFIRMED 已停止接收新任务，设备资源释放未确认。')
                    raise
                except ProviderNetworkError as error:
                    check_cancel()
                    # execute 仅在清理完成后传播原异常；隔离检查仍须先于恢复播报。
                    registry.check_resources(context, {'speaker'})
                    audio_output.ensure_idle()
                    context.cancelled.clear()
                    logger.error('TURN_NETWORK_ERROR %s', type(error).__name__)
                    reset_conversation()
                    microphone.idle(generation)
                    recover_prompt(NETWORK_ERROR_PROMPT, generation)
                except Exception as error:
                    check_cancel()
                    if microphone.error:
                        raise microphone.error
                    # execute 已等待本轮清理；先确认资源可用，再解除本轮取消，允许恢复播报。
                    registry.check_resources(context, {'speaker'})
                    audio_output.ensure_idle()
                    context.cancelled.clear()
                    if isinstance(error, ValueError):
                        logger.error('TURN_ERROR %s %s', type(error).__name__, value_error_detail(error))
                    else:
                        logger.error('TURN_ERROR %s', type(error).__name__)
                    if isinstance(error, AudioError):
                        logger.error('AUDIO_ERROR %s', str(error))
                    reset_conversation()
                    microphone.idle(generation)
                    recover_prompt(prompts['error'], generation)
                logger.info('TURN_SECONDS %s', round(time.monotonic() - turn_started, 3))
                if microphone.phase == 'listening':
                    logger.info('VOICE_WINDOW_OPEN %.1fs · 等待原厂 VAD 音频', max(0, microphone.deadline - time.monotonic()))
            # 告别语失败也必须退出并恢复门控，不能进入下一轮错误恢复。
            speak(prompts['exit'])
        finally:
            reset_conversation()
            context.cancelled.set()
            try:
                if bridge:
                    bridge.close()
            finally:
                try:
                    microphone.close()
                finally:
                    audio_output.close()
