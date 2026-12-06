# What the Mac program window (Contents/MacOS/pdf-remediator) runs, from Contents/Resources/app. --no-open makes sure the service
# is running (the window shows its page); --stop asks the service to stop (the window does that when it closes).
# The program is inside the signed app and is never written to; the saved reviews are in /Users/Shared/PDF Remediator, which
# every account on this Mac can use (pdf_remediator/shared_folder.py).
from pathlib import Path
import sys
from pdf_remediator.launcher import launch, stop
from pdf_remediator.shared_folder import SHARED, ensure
root = Path(__file__).resolve().parent
data_dir, config = SHARED / "output/review-app", root / "local-runtime.toml"
arguments = sys.argv[1:]
if arguments == ["--stop"]:
    stop(data_dir=data_dir)
else:
    ensure()
    launch(data_dir=data_dir, config_path=config, open_browser=arguments != ["--no-open"])
