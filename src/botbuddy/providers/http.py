"""为同一次语音规划中的连续请求复用 HTTPS 连接，结束后立即关闭。"""
from contextlib import contextmanager
from contextvars import ContextVar
import http.client
import urllib.request


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """限制模型请求只访问已配置的主机。"""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        """遇到重定向时停止，避免把请求转发到其他地址。"""
        raise ValueError("接口发生重定向，请核对 API Host。")


class _PlanningHTTPS(urllib.request.HTTPSHandler):
    """仅用于同一次语音规划中串行的 HTTPS POST。"""
    connection = None
    host = None

    def https_open(self, req):
        # 代理隧道及代理认证仍交由标准处理器处理。
        """直连时按目标主机复用连接，代理请求交给标准库。"""
        if req.has_proxy() or getattr(req, '_tunnel_host', None):
            return super().https_open(req)
        if self.host != req.host:
            self.close()
            self.connection = http.client.HTTPSConnection(req.host, timeout=req.timeout, context=self._context)
            self.host = req.host
        self.connection.request(req.get_method(), req.selector, req.data, dict(req.header_items()))
        response = self.connection.getresponse()
        response.url = req.full_url
        response.msg = response.reason
        return response

    def close(self):
        """释放本次规划持有的连接和主机记录。"""
        if self.connection is not None:
            self.connection.close()
            self.connection = self.host = None


_planning_opener = ContextVar('planning_opener', default=None)


@contextmanager
def planning_connection():
    """把连接限定在一次规划内，嵌套调用结束时还原上层上下文。"""
    handler = _PlanningHTTPS()
    token = _planning_opener.set(urllib.request.build_opener(NoRedirect, handler))
    try:
        yield
    finally:
        _planning_opener.reset(token)
        handler.close()


def open_model_request(request):
    """使用本轮连接发起有限时的请求，独立调用使用一次性连接。"""
    opener = _planning_opener.get() or urllib.request.build_opener(NoRedirect)
    return opener.open(request, timeout=30)
