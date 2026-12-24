"""The control group: Antigravity alone, one prompt, same spec and same settings as the harness.

    python benchmarks/ledger/solo.py <empty folder>      # run it in the Harness folder, for harness.toml
"""

import asyncio
import shutil
import sys
import time
from pathlib import Path

from harness.config import Settings
from harness.executor import AgyBridgeExecutor

SPEC = Path(__file__).with_name("SPEC.md")


async def main(folder: Path) -> int:
    s = Settings.from_env()
    folder.mkdir(parents=True, exist_ok=True)
    if any(folder.iterdir()):
        print(f"{folder} is not empty; use a new folder so both teams start from nothing", file=sys.stderr)
        return 1
    shutil.copy(SPEC, folder / "SPEC.md")
    prompt = SPEC.read_text(encoding="utf-8") + "\n\nBuild all of this in the working folder, and test it before you finish."
    started = time.time()
    async with AgyBridgeExecutor(s.agy_command, s.agy_model, s.agy_timeout) as ex:
        out = await ex.run(prompt, str(folder))
    print(f"{'ERROR' if out.is_error else 'Finished'} after {(time.time() - started) / 60:.1f} minutes\n\n{out.output[-3000:]}")
    return 1 if out.is_error else 0


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    raise SystemExit(asyncio.run(main(Path(sys.argv[1]).resolve())))
