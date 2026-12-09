"""Checks that run against real saves, because that is what there is.

There is no fixture for a Scrap Mechanic world. The formats this tool reads
were recovered by measuring saves, and the only thing that can say a decoder is
right is the game's own output -- so these run over whatever saves and whatever
game install this PC has, and say how many of each they found. A claim like
"every row re-encodes byte for byte" means nothing without the count beside it.

    python -m tests            everything, over every save
    python -m tests --quick    one save, fewer samples
    python -m tests place      one group

A check that has nothing to run on is skipped and said to be skipped. It is
never quietly counted as a pass.
"""


class Report(object):
    """Somewhere to put a result, and the count that makes it mean something."""

    def __init__(self):
        self.passed = []
        self.failed = []
        self.skipped = []

    def check(self, name, ok, detail=""):
        (self.passed if ok else self.failed).append(name)
        print("    %-56s %s %s" % (name[:56], "pass" if ok else "FAIL", detail))
        return ok

    def skip(self, name, why):
        self.skipped.append(name)
        print("    %-56s skip %s" % (name[:56], why))

    def note(self, text):
        print("      %s" % text)

    def group(self, name):
        print("\n  %s" % name)

    @property
    def ok(self):
        return not self.failed
