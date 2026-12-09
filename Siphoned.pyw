"""Start Siphoned with no window at all (double-click, or Windows sign-in).

Messages go to data/siphoned.log. Stop Siphoned from the dashboard.
"""
import sys

from siphoned.launcher import main

sys.exit(main(["--headless", *sys.argv[1:]]))
