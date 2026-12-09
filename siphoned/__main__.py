import sys

if sys.version_info < (3, 10):
    print("Siphoned needs Python 3.10 or newer: https://www.python.org/downloads/")
    sys.exit(2)

from .launcher import main  # noqa: E402

sys.exit(main())
