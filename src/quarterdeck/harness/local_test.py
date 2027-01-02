"""The program a disposable test seat runs on a local endpoint without a key (raise_test): the framework's one choice for
that case, kept beside the adapters so that no module outside harness/ names a program. A subscription's program comes
from its provider (native_for); only a local endpoint, which several programs can serve, needs this choice."""

ENDPOINT_PROGRAM = "pi"


def endpoint_program() -> str:
    """The program a test seat runs on a local endpoint."""
    return ENDPOINT_PROGRAM
