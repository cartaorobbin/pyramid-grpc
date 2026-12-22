from contextlib import ExitStack, contextmanager
from typing import Any, Callable, Iterator

from grpc import ServicerContext
from grpc_interceptor import ServerInterceptor
from pyramid.registry import Registry
from pyramid.request import Request


def _get_authorization(meta, auth_header):
    for item in meta:
        if item.key.lower() == auth_header:
            return item.value


@contextmanager
def _make_request(registry: Registry) -> Iterator[Request]:
    from pyramid.scripting import prepare

    with prepare(registry=registry) as env:
        yield env["request"]


def _stream(response: Iterator[Any], scope: ExitStack) -> Iterator[Any]:
    with scope:
        yield from response


class RequestInterseptor(ServerInterceptor):
    extra_environ: dict | None = None

    def __init__(self, registry):
        self.pyramid_regsitry = registry

    def intercept(
        self,
        method: Callable,
        request: Any,
        context: ServicerContext,
        method_name: str,
    ) -> Any:
        with ExitStack() as scope:
            pyramid_request = scope.enter_context(_make_request(self.pyramid_regsitry))

            pyramid_request.environ.update(self.extra_environ or {})

            auth = _get_authorization(
                context.invocation_metadata(), self.pyramid_regsitry.settings.get("grpc.auth_header", "authorization")
            )
            if auth:
                pyramid_request.environ.update({"HTTP_AUTHORIZATION": auth})

            context.pyramid_request = pyramid_request

            response = method(request, context)
            if isinstance(response, Iterator):
                # The body of a streaming method runs after this returns and still needs the request.
                return _stream(response, scope.pop_all())
            return response
