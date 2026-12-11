#!/usr/bin/env bash
set -euo pipefail
# تحقق من بصمات مصدر webapp/ الموثقة في MANIFEST.sha256
cd "$(dirname "$0")/webapp"
sha256sum -c ../MANIFEST.sha256
