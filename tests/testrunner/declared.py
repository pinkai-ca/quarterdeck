"""Stage the reviewed, local distributions for an opt-in test environment."""

import hashlib
import os
from pathlib import Path
import stat
import tomllib

from .layout import Refused


# Published sha256 and size of the exact filename at https://pypi.org/pypi/{project}/{version}/json.
# Version and Python/platform tags are part of each name. The interpreter supplies its own bundled pip.
WHEELS = {
    'execnet-2.1.2-py3-none-any.whl': (40708,
        '67fba928dd5a544b783f6056f449e5e3931a5c378b128bc18501f7ea79e296ec'),
    'iniconfig-2.1.0-py3-none-any.whl': (6050,
        '9deba5723312380e77435581c6bf4935c94cbfab9b1ed33ef8d238ea168eb760'),
    'packaging-26.0-py3-none-any.whl': (74366,
        'b36f1fef9334a5588b4166f8bcd26a14e521f2b55e6b9de3aaa80d3ff7a37529'),
    'pluggy-1.6.0-py3-none-any.whl': (20538,
        'e920276dd6813095e9377c0bc5566d94c932c33b27a3e3945d8389c374dd4746'),
    'pygments-2.19.2-py3-none-any.whl': (1225217,
        '86540386c03d588bb81d44bc3928634ff26449851e99741617ecb9037ee5ec0b'),
    'pytest-9.0.2-py3-none-any.whl': (374801,
        '711ffd45bf766d5264d487b917733b453d917afd2b0ad65223959f59089f875b'),
    'pytest_xdist-3.8.0-py3-none-any.whl': (46396,
        '202ca578cfeb7370784a8c33d6d05bc6e13b4f25b5053c30a152269fd10f0b88'),
    'setuptools-78.1.1-py3-none-any.whl': (1256462,
        'c3a9c4211ff4c309edb8b8c4f1cbfa7ae324c4ba9f91ff254e3d305b9fd54561'),
    'wheel-0.46.3-py3-none-any.whl': (30557,
        '4b399d56c9d9338230118d705d9737a2a468ccca63d5e813e2a4fc7815d8bc4d'),
}


def declaration(checkout):
    """No resolver, remote requirement or silently missing extra when the declaration changes."""
    with (checkout / 'pyproject.toml').open('rb') as stream:
        data = tomllib.load(stream)
    project = data['project']
    if (project.get('dependencies') != [] or project.get('dynamic')
            or project.get('optional-dependencies', {}).get('dev') != ['pytest>=8', 'pytest-xdist>=3']
            or data.get('build-system') != {'requires': ['setuptools>=68'], 'build-backend': 'setuptools.build_meta'}):
        raise Refused('review the declared package pins for this project declaration')


def stage(root, scratch):
    """Copy just the bytes verified through the project control directory, before launching setup."""
    folder = scratch / 'wheels'
    folder.mkdir(mode=0o700)
    source = root.child('wheels')
    try:
        for name, (size, digest) in WHEELS.items():
            try:
                fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=source)
                with os.fdopen(fd, 'rb') as stream:
                    info = os.fstat(fd)
                    if not stat.S_ISREG(info.st_mode) or info.st_size != size:
                        raise Refused(f'wrong file or length for declared wheel {name}')
                    data = stream.read(size + 1)
            except OSError as error:
                raise Refused(f'missing or unreadable declared wheel {name} in .testruns/wheels') from error
            if len(data) != size or hashlib.sha256(data).hexdigest() != digest:
                raise Refused(f'digest mismatch for declared wheel {name}')
            (folder / name).write_bytes(data)
    finally:
        os.close(source)
    return folder


def steps(python, venv, checkout, folder):
    """Use ensurepip from the interpreter, local wheels only and the target's own editable project."""
    pip = [venv / 'bin/python', '-I', '-m', 'pip']
    install = [*pip, 'install', '--no-index', '--no-deps', '--no-build-isolation', '--no-cache-dir', '-q']
    return [
        ('venv', [python, '-I', '-m', 'venv', venv]),
        ('declared wheels', [*install, *(folder / name for name in WHEELS)]),
        ('editable dev', [*install, '-e', str(checkout) + '[dev]']),
        ('package check', [*pip, 'check']),
    ]


def verify_roles(folder: Path, workers: int):
    roles = {'main', *(f'gw{i}' for i in range(workers))}
    roles.update(path.stem for path in folder.glob('*.jsonl'))
    for role in sorted(roles):
        mark = folder / (role + '.origins')
        if not mark.is_file() or mark.read_bytes() != b'start\nfinish\n':
            raise Refused(f'declared import proof missing or failed for {role}')
    return sorted(roles)
