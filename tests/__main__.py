"""Run the checks.

    python -m tests                 everything, over every save on this PC
    python -m tests --quick         one save, fewer samples
    python -m tests place ground    only those groups
"""

import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tests import Report                                    # noqa: E402
from tests import (test_bits, test_caves, test_edit,         # noqa: E402
                   test_elevation,
                   test_ground, test_mesher, test_page3d, test_place,
                   test_rock, test_viewergl)

GROUPS = (("place", test_place), ("elevation", test_elevation),
          ("ground", test_ground),
          ("edit", test_edit), ("window", test_viewergl),
          ("mesh", test_mesher), ("page3d", test_page3d),
          ("rock", test_rock), ("caves", test_caves), ("bits", test_bits))


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    quick = "--quick" in argv
    if quick:
        argv.remove("--quick")
    wanted = [a for a in argv if not a.startswith("-")]
    game_dir = None
    for a in list(argv):
        if a.startswith("--game="):
            game_dir = a.split("=", 1)[1]

    from smmap import discover

    saves = discover.find_saves()
    game = game_dir or discover.find_game()
    print("\n  smmap checks%s" % ("  (quick)" if quick else ""))
    print("  %d save(s) on this PC, game %s"
          % (len(saves), game or "not found"))
    if not saves:
        print("\n  Nothing to check against: no Scrap Mechanic saves found.")
        return 2

    rep = Report()
    t0 = time.time()
    for name, mod in GROUPS:
        if wanted and name not in wanted:
            continue
        mod.run(rep, saves, game, quick)
    print("\n  %d passed, %d failed, %d skipped in %.1fs"
          % (len(rep.passed), len(rep.failed), len(rep.skipped),
             time.time() - t0))
    if rep.failed:
        for name in rep.failed:
            print("    FAILED  %s" % name)
    return 0 if rep.ok else 1


if __name__ == "__main__":
    sys.exit(main())
