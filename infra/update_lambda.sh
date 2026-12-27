#!/usr/bin/env bash
# Rebuild the Lambda package and upload it to the existing mediashelf-api function.
# Usage: infra/update_lambda.sh
# Needs: python3 with pip, zip, and the AWS CLI signed in (aws login).
set -euo pipefail
cd "$(dirname "$0")/.."

rm -rf build && mkdir -p build/package
# Lambda runs Linux on arm64 with Python 3.13: download wheels for that, not for this Mac.
python3 -m pip install -q --target build/package \
  --platform manylinux2014_aarch64 --implementation cp --python-version 3.13 \
  --only-binary=:all: -r api/requirements.txt
cp api/handler.py build/package/
(cd build/package && zip -q -r ../mediashelf-api.zip . -x '*.pyc' '__pycache__/*')

aws lambda update-function-code --function-name mediashelf-api \
  --zip-file fileb://build/mediashelf-api.zip --query 'LastUpdateStatus' --output text
aws lambda wait function-updated-v2 --function-name mediashelf-api
echo "mediashelf-api updated."
