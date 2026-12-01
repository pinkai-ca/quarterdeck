"""A sign-in resume whose relaunch met a busy post: the attempt was not made, so it is not counted and no alarm goes;
the next pass tries the resume again. Local metadata stand-ins only; no program starts."""

from quarterdeck import auth_failure
from quarterdeck.seat import TransitionBusy

from .test_authentication_failures import environment


def test_a_busy_post_returns_the_attempt_and_the_next_pass_resumes(tmp_path, monkeypatch):
    _, _, seat, _, service = environment(tmp_path, monkeypatch)
    service.relaunch.side_effect = [TransitionBusy('synthetic: its post is busy'), 'synthetic resumed proof']
    auth_failure.run(service)
    assert not auth_failure._path(seat).exists(), 'the attempt journal is as it was: no file'
    service.needs_human.assert_not_called()
    assert 'sign-in resume waits: its post is busy for the moment' in service.log.call_args.kwargs['proof']
    auth_failure.run(service)
    assert service.relaunch.call_count == 2, 'the next pass tried again'
    assert auth_failure._path(seat).exists()
    service.needs_human.assert_not_called()
