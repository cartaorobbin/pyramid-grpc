from concurrent import futures

import grpc
import pytest
from pyramid.threadlocal import get_current_request, manager


@pytest.fixture
def worker():
    """The server's only worker thread, so work submitted here runs after the call before it has ended."""
    with futures.ThreadPoolExecutor(max_workers=1) as pool:
        yield pool


@pytest.fixture
def stack_depth(worker):
    """Read how many requests the worker thread still holds."""

    def _stack_depth():
        return worker.submit(lambda: len(manager.stack)).result(timeout=10)

    return _stack_depth


@pytest.fixture
def finished():
    """Requests whose finished callback ran."""
    return []


@pytest.fixture
def channel(app_config, worker, finished):
    """Channel to a server that runs the interceptors ``includeme`` registers."""

    def succeed(request, context):
        context.pyramid_request.add_finished_callback(finished.append)
        return b"hello"

    def fail(request, context):
        context.pyramid_request.add_finished_callback(finished.append)
        raise ValueError("failed call")

    def stream(request, context):
        context.pyramid_request.add_finished_callback(finished.append)
        yield str(get_current_request() is context.pyramid_request).encode()
        yield str(get_current_request() is context.pyramid_request).encode()

    def fail_stream(request, context):
        context.pyramid_request.add_finished_callback(finished.append)
        yield b"hello"
        raise ValueError("failed stream")

    def stream_forever(request, context):
        context.pyramid_request.add_finished_callback(finished.append)
        while True:
            yield b"hello"

    server = grpc.server(worker, interceptors=app_config.registry.grpc_interceptors)
    server.add_generic_rpc_handlers(
        (
            grpc.method_handlers_generic_handler(
                "tests.Release",
                {
                    "Succeed": grpc.unary_unary_rpc_method_handler(succeed),
                    "Fail": grpc.unary_unary_rpc_method_handler(fail),
                    "Stream": grpc.unary_stream_rpc_method_handler(stream),
                    "FailStream": grpc.unary_stream_rpc_method_handler(fail_stream),
                    "StreamForever": grpc.unary_stream_rpc_method_handler(stream_forever),
                },
            ),
        )
    )
    port = server.add_insecure_port("127.0.0.1:0")
    server.start()
    with grpc.insecure_channel(f"127.0.0.1:{port}") as channel:
        yield channel
    server.stop(grace=None).wait()


def test_successful_call_releases_request(channel, stack_depth, finished):
    """A call that returns leaves no request on the thread."""
    assert channel.unary_unary("/tests.Release/Succeed")(b"") == b"hello"

    assert stack_depth() == 0
    assert len(finished) == 1


def test_failed_call_releases_request(channel, stack_depth, finished):
    """A call that raises leaves no request on the thread."""
    with pytest.raises(grpc.RpcError, match="failed call"):
        channel.unary_unary("/tests.Release/Fail")(b"")

    assert stack_depth() == 0
    assert len(finished) == 1


def test_stream_keeps_request_until_it_ends(channel, stack_depth, finished):
    """The request stays current for every response and is released after the last one."""
    assert list(channel.unary_stream("/tests.Release/Stream")(b"")) == [b"True", b"True"]

    assert stack_depth() == 0
    assert len(finished) == 1


def test_failed_stream_releases_request(channel, stack_depth, finished):
    """A stream that raises midway leaves no request on the thread."""
    with pytest.raises(grpc.RpcError, match="failed stream"):
        list(channel.unary_stream("/tests.Release/FailStream")(b""))

    assert stack_depth() == 0
    assert len(finished) == 1


def test_cancelled_stream_releases_request(channel, stack_depth, finished):
    """A stream the client cancels leaves no request on the thread."""
    responses = channel.unary_stream("/tests.Release/StreamForever")(b"")
    assert next(responses) == b"hello"
    responses.cancel()

    assert stack_depth() == 0
    assert len(finished) == 1
