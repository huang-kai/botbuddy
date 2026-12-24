"""为 SDK 客户端提供 PlayTts 服务，回调只接收请求，由主线程在收音暂停时播报。"""
import logging
import time

from botbuddy.config.storage import SetupError
from botbuddy.providers.errors import ProviderNetworkError

logger = logging.getLogger(__name__)

ENDPOINTS = {
    # 保留旧选项的通信协议，避免已有 ROS 客户端失联。
    'namespaced': '/primebuddy/PlayTts',
    'botbuddy': '/botbuddy/PlayTts',
    'native': '/aimdk_5Fmsgs/srv/PlayTts',
}


def sdk_types():
    """核对机载 PlayTts 和 CommonState 的必需字段，不依赖转写消息类型。"""
    try:
        from aimdk_msgs.msg import CommonState
        from aimdk_msgs.srv import PlayTts
        # 检查实际安装的生成类型，不复制或覆盖机器人上的消息包。
        request, response = PlayTts.Request(), PlayTts.Response()
        request.header.header.stamp
        for name in ('text', 'priority_weight', 'domain', 'trace_id'):
            getattr(request.tts_req, name)
            getattr(response.tts_resp, name)
        request.tts_req.is_interrupted
        request.tts_req.priority_level.value
        response.tts_resp.priority_level.value
        response.tts_resp.is_success
        response.tts_resp.error_message
        response.tts_resp.estimated_duration
        response.header.header.stamp
        response.header.header.code
        response.header.status.value
        response.header.status.reason
        response.header.message
        CommonState.SUCCESS, CommonState.FAILURE
        CommonState.REASON_NOT_SUPPORTED, CommonState.REASON_TASK_RUNNING, CommonState.REASON_ENGINE_NOT_READY
    except (ImportError, AttributeError):
        raise SetupError('SDK 语音类型不可用或字段不匹配。请使用系统 Python，加载目标 T1/Q1 已安装的 ROS/aimdk_msgs setup.bash；不要覆盖原厂消息包。') from None
    return PlayTts, CommonState


class SdkBridge:
    """管理一个 TTS 服务入口和一个待播请求，与宿主共享播放时段。"""
    def __init__(self, node, mode, available=lambda: True):
        """选择服务地址并保持忙碌状态，直到语音主循环开始接单。"""
        self.node, self.available = node, available
        self.service_name = ENDPOINTS[mode]
        self.tts_type, self.state = sdk_types()
        self.service = None
        self.pending = None
        self.busy = True
        self.error = None
        self.checked_at = 0

    def check(self, force=False):
        """检查其他 ROS 节点是否已提供同名服务，冲突时停止接单。"""
        if self.error:
            raise self.error
        if not force and time.monotonic() - self.checked_at < 1:
            return
        own = (self.node.get_name(), self.node.get_namespace())
        try:
            occupied = False
            for name, namespace in self.node.get_node_names_and_namespaces():
                if (name, namespace) != own:
                    services = self.node.get_service_names_and_types_by_node(name, namespace)
                    occupied |= any(service == self.service_name for service, _ in services)
            if occupied:
                raise SetupError('SDK 语音入口已被其他节点占用。请使用 --sdk-bridge namespaced 并重映射旧客户端；不要同时启动同名服务。')
        except Exception as error:
            self.error = error if isinstance(error, SetupError) else SetupError('无法确认 SDK 语音入口是否空闲，请检查 ROS 图后重试。')
            raise self.error from None
        self.checked_at = time.monotonic()

    def start(self):
        """确认入口空闲后注册当前命名空间的 PlayTts 服务。"""
        self.check(force=True)
        self.service = self.node.create_service(self.tts_type, self.service_name, self.on_tts)

    def on_tts(self, request, response):
        """校验文本、优先级和忙闲状态，只返回本次请求是否已接受。"""
        item, result = request.tts_req, response.tts_resp
        for name in ('text', 'priority_weight', 'domain', 'trace_id'):
            setattr(result, name, getattr(item, name))
        result.priority_level.value = item.priority_level.value
        reason = ''
        reason_code = self.state.REASON_NOT_SUPPORTED
        try:
            self.check(force=True)
            if not item.text.strip() or len(item.text) > 100 or not item.domain.strip():
                reason = '需要 1–100 字文本和非空 domain。'
            elif item.priority_level.value != 6 or item.priority_weight != 0:
                reason = '首版仅支持 INTERACTION_L6、weight=0；不支持优先级排队或抢占。'
            elif self.busy or self.pending is not None or not self.available():
                reason = '框架正在收音、处理任务或播音，本次请求未接受。'
                reason_code = self.state.REASON_TASK_RUNNING
        except SetupError:
            reason = 'SDK 入口冲突或 ROS 图不可用，本次请求未接受。'
            reason_code = self.state.REASON_ENGINE_NOT_READY
        if not reason:
            self.pending = item.text
        accepted = not reason
        response.header.header.stamp = self.node.get_clock().now().to_msg()
        response.header.header.code = 0 if accepted else 1
        response.header.status.value = self.state.SUCCESS if accepted else self.state.FAILURE
        response.header.status.reason = 0 if accepted else reason_code
        response.header.message = reason or '请求已接受，不代表播放完成。'
        result.is_success, result.error_message, result.estimated_duration = accepted, reason, 0
        return response

    def drain(self, speak, microphone):
        """在主线程消耗待播请求，按播放结果和原收音状态决定能否继续接话。"""
        if self.pending is None:
            return
        self.check(force=True)
        self.busy = True
        generation, phase = microphone.generation, microphone.phase
        microphone.idle(generation)
        completed = False
        try:
            # 仅主循环调用，沿用已有音频锁及完成回调，避免把自己的声音当成新指令。
            finished = (lambda: microphone.listen(generation)) if phase == 'listening' else None
            speak(self.pending, on_finished=finished)
            completed = True
        except ProviderNetworkError:
            # 先由 finally 释放请求槽，再交给语音会话播报离线网络提示。
            raise
        except Exception as error:
            logger.error('SDK_TTS_PLAYBACK_FAILED %s', type(error).__name__)
        finally:
            self.pending = None
            self.busy = False
            if not completed or phase != 'listening':
                microphone.wait_for_listening(generation)

    def close(self):
        """停止接单，丢弃未播请求并销毁本实例创建的服务。"""
        self.busy = True
        self.pending = None
        if self.service is not None:
            self.node.destroy_service(self.service)
            self.service = None
