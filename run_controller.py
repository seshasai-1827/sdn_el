#!/usr/bin/env python3
"""
Entry point to launch the os-ken SDN controller inside ryu-venv
without needing the osken-manager console script.
"""

import sys
from os_ken.cmd.manager import main


if __name__ == "__main__":
    default_args = ["/home/storm1827/sdn-slicing/slice_controller.py"]
    sys.argv = [sys.argv[0]] + (sys.argv[1:] if len(sys.argv) > 1 else default_args)
    sys.exit(main())