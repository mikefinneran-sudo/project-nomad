"""Run a script from this folder under the Python that holds the mini's NAS permission."""
import os, subprocess, sys
K = os.path.expanduser("~/kiwix/add")
sys.exit(subprocess.call(["/bin/bash", os.path.join(K, os.path.basename(sys.argv[1]))]))
