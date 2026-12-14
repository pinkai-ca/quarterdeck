"""A stand-in private server's command answer: born with ``environment``, its global environment is that, as tmux's
is (Tmux.private(environment=...)); every other command answers as the stand-ins always have."""


def answer(environment, default='80x24\n'):
    def run(*args):
        if args[:2] == ('show-environment', '-g'):
            return ''.join(f'{name}={value}\n' for name, value in (environment or {}).items())
        return default
    return run
