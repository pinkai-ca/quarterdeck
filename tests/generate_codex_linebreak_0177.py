"""Write harness/codex_linebreak_0177_source.py from unicode-linebreak 0.1.5, as Codex 0.177.1 pins it.

Run by hand, with the crate crates.io serves at https://static.crates.io/crates/unicode-linebreak/0.1.5/download:

    python3 -I tests/generate_codex_linebreak_0177.py <path to unicode-linebreak-0.1.5.crate>

The crate's sha256 must equal the checksum codex-rs/Cargo.lock pins for it at rust-v0.177.1, or nothing is written.
src/tables.rs (the class trie and the pair table) and src/shared.rs (the class order and the trie's constants) are read
from the archive in memory, nothing extracted to disk, and copied byte for byte into string constants, each with its
own sha256 beside it. The crate is Apache-2.0; its notice is carried in the written module.
"""

import hashlib
import io
from pathlib import Path
import sys
import tarfile

LOCK_CHECKSUM = '3b09c83c3c29d37506a3e260c08c03743a6bb66a9cd432c6934ab501a190571f'  # codex-rs/Cargo.lock, rust-v0.177.1
MEMBERS = {'TABLES_RS': 'unicode-linebreak-0.1.5/src/tables.rs', 'SHARED_RS': 'unicode-linebreak-0.1.5/src/shared.rs'}
OUT = Path(__file__).resolve().parents[1] / 'src' / 'quarterdeck' / 'harness' / 'codex_linebreak_0177_source.py'

HEAD = '''"""unicode-linebreak 0.1.5's tables.rs and shared.rs, byte for byte, as Codex 0.177.1 pins the crate.

Written by tests/generate_codex_linebreak_0177.py from the crate whose sha256 is CRATE_SHA256, the checksum
codex-rs/Cargo.lock pins at rust-v0.177.1. Never edited by hand: codex_linebreak_0177 checks both digests before it
reads either text. unicode-linebreak, by Axel Forsman, is licensed under the Apache License,
Version 2.0 (https://www.apache.org/licenses/LICENSE-2.0); these two files are unmodified.
"""
'''


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(__doc__.strip())
        return 2
    crate = Path(argv[1]).read_bytes()
    digest = hashlib.sha256(crate).hexdigest()
    if digest != LOCK_CHECKSUM:
        print(f'refused: the crate is {digest}, not the {LOCK_CHECKSUM} rust-v0.177.1 pins; nothing written')
        return 1
    texts = {}
    with tarfile.open(fileobj=io.BytesIO(crate), mode='r:gz') as archive:
        for name, member in MEMBERS.items():
            stream = archive.extractfile(archive.getmember(member))
            if stream is None:
                print(f'refused: {member} is not a file in the crate; nothing written')
                return 1
            texts[name] = stream.read()
    lines = [HEAD, f"CRATE_SHA256 = '{digest}'"]
    for name, raw in texts.items():
        lines.append(f"{name.removesuffix('_RS')}_SHA256 = '{hashlib.sha256(raw).hexdigest()}'")
    for name, raw in texts.items():
        text = raw.decode('utf-8')
        if "'''" in text or '\\' in text or '\r' in text:
            print(f'refused: {MEMBERS[name]} cannot be carried verbatim in a raw string; nothing written')
            return 1
        lines.append(f"{name} = r'''{text}'''")
    OUT.write_text('\n'.join(lines) + '\n')
    print(f'wrote {OUT.name} from the crate {digest}')
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
