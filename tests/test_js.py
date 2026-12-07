"""The pages' check links, QR codes and signed receipt checks are tested with Node's own test runner, when Node is
installed."""
import shutil
import subprocess
from pathlib import Path

import pytest

PROJECT = Path(__file__).parent.parent


@pytest.mark.skipif(shutil.which('node') is None, reason='Node is not installed')
def test_check_links_wallet_app_links_qr_codes_and_receipt_checks():
    done = subprocess.run(['node', '--test', 'tests/js/link.test.mjs', 'tests/js/qr.test.mjs',
                           'tests/js/receipts.test.mjs'], cwd=PROJECT,
                          capture_output=True, text=True, encoding='utf-8', timeout=120, check=False)
    assert done.returncode == 0, done.stdout[-3000:] + done.stderr[-2000:]
