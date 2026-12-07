# What the Mac program window (Contents/MacOS/pdf-remediator) runs, from Contents/Resources/app. --no-open makes sure the service
# is running (the window shows its page); --stop asks the service to stop (the window does that when it closes).
# The program is inside the signed app and is never written to; this account's saved reviews are in
# ~/Library/Application Support/PDF Remediator, which only this account can read (pdf_remediator/private_folder.py).
import os
from pathlib import Path
import sys
os.umask(0o077)  # every file and folder the service makes is this account's alone (the session file holds the service's key)
from pdf_remediator.launcher import launch, stop
from pdf_remediator.private_folder import DATA, ensure
root = Path(__file__).resolve().parent
data_dir, config = DATA / "output/review-app", root / "local-runtime.toml"
arguments = sys.argv[1:]
if arguments == ["--stop"]:
    stop(data_dir=data_dir)
else:
    ensure()
    launch(data_dir=data_dir, config_path=config, open_browser=arguments != ["--no-open"])
