"""在 SoC 0 的独立 ROS 进程中读写模式，避免 Agent 重启后的旧客户端失效。"""
import os
import json
import sys
import time

class ModeRpcError(RuntimeError):
    def __init__(self, service, reason):
        self.service, self.reason = service, reason
        super().__init__(service + ': ' + reason)


def main():
    import rclpy
    from aimdk_msgs.msg import AgentPropertyIdType, AgentPropertiesValue
    from aimdk_msgs.srv import GetAgentPropertiesRequest, SetAgentPropertiesRequest

    if len(sys.argv) > 2 or len(sys.argv) == 2 and sys.argv[1] not in ('normal', 'only_voice'):
        raise ModeRpcError('arguments', 'unsupported_mode')
    rclpy.init()
    node = rclpy.create_node('botbuddy_agent_mode_' + str(os.getpid()))
    clients = {}
    try:
        if AgentPropertyIdType.AGENT_PROPERTY_RUN_MODE != 2:
            raise RuntimeError('模式属性定义不匹配')

        services = [GetAgentPropertiesRequest]
        if len(sys.argv) == 2:
            services.append(SetAgentPropertiesRequest)
        for service in services:
            clients[service] = node.create_client(service, '/aimdk_5Fmsgs/srv/' + service.__name__)
        for service, client in clients.items():
            if not client.wait_for_service(timeout_sec=20):
                raise ModeRpcError(service.__name__, 'service_unavailable')
        def call(service, request):
            client = clients[service]
            deadline = time.monotonic() + 15
            while True:
                request.header.header.stamp = node.get_clock().now().to_msg()
                future = client.call_async(request)
                # 发现期间首个只读请求可能丢失；成功即继续，写请求始终只发一次。
                remaining = max(0, deadline - time.monotonic())
                timeout = min(1, remaining) if service is GetAgentPropertiesRequest else remaining
                rclpy.spin_until_future_complete(node, future, timeout_sec=timeout)
                if future.done():
                    break
                client.remove_pending_request(future)
                if service is not GetAgentPropertiesRequest or time.monotonic() >= deadline:
                    raise ModeRpcError(service.__name__, 'response_timeout')
            response = future.result()
            if response is None:
                raise ModeRpcError(service.__name__, 'empty_response')
            if response.header.header.code != 0:
                raise ModeRpcError(service.__name__, 'response_code_' + str(response.header.header.code))
            return response

        def read_mode():
            request = GetAgentPropertiesRequest.Request()
            request.property_ids = [AgentPropertyIdType(value=2)]
            response = call(GetAgentPropertiesRequest, request)
            if response.header.status.value != 1:
                raise ModeRpcError(GetAgentPropertiesRequest.__name__, 'read_rejected')
            values = [p.value for p in response.contents.properties if p.key.value == 2]
            if len(values) != 1 or values[0] not in ('normal', 'only_voice'):
                raise ModeRpcError(GetAgentPropertiesRequest.__name__, 'invalid_mode')
            return values[0]

        write_response_timeout = False
        if len(sys.argv) == 2:
            # 只读握手失败时不写模式；SET 始终最多一次。
            read_mode()
            request = SetAgentPropertiesRequest.Request()
            request.contents.properties = [AgentPropertiesValue(
                key=AgentPropertyIdType(value=2), value=sys.argv[1])]
            try:
                response = call(SetAgentPropertiesRequest, request)
            except ModeRpcError as error:
                if error.reason != 'response_timeout':
                    raise
                # 写入可能已生效；不重发写请求，用已完成发现的只读客户端核对实际模式。
                write_response_timeout = True
            else:
                if response.header.status.value not in (0, 1):
                    raise ModeRpcError(SetAgentPropertiesRequest.__name__, 'write_rejected')
        mode = read_mode()
        if len(sys.argv) == 2 and mode != sys.argv[1]:
            raise ModeRpcError(GetAgentPropertiesRequest.__name__,
                'readback_mismatch expected=' + sys.argv[1] + ' actual=' + mode
                + ' write_response_timeout=' + str(write_response_timeout))
        print(json.dumps({'mode': mode, 'write_response_timeout': write_response_timeout}))
    finally:
        for client in clients.values():
            node.destroy_client(client)
        node.destroy_node()
        rclpy.shutdown()


if __name__ == '__main__':
    try:
        main()
    except ModeRpcError as error:
        print(json.dumps({'error': {'service': error.service, 'reason': error.reason}}))
        raise SystemExit(1)
