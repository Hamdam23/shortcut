import os
import tempfile

os.environ["VIDEO_REPORT_HOME"] = tempfile.mkdtemp()  # never touch the real history
os.environ["APP_PASSWORD"] = "test-password-123"
