# AWS setup (done by hand with the AWS CLI, region us-east-2)

These are the one-time commands used to create the API. They're recorded here
so the setup is reviewable and repeatable; a SAM template will replace them later.
To ship code changes afterward, run `infra/update_lambda.sh`.

## 1. Database connection string in Parameter Store

SecureString `/mediashelf/prod/database-url`, encrypted with the AWS-managed
`aws/ssm` key. Value: the pooled production connection string for the read-only
`mediashelf_api` login, piped from the Neon CLI so it is never displayed:

```sh
neon connection-string production --role-name mediashelf_api --pooled | tr -d '\n' |
  aws ssm put-parameter --name /mediashelf/prod/database-url --type SecureString \
    --key-id alias/aws/ssm --value file:///dev/stdin
```

## 2. Execution role (least privilege)

`lambda-permissions-policy.json` uses the placeholders `ACCOUNT_ID` and
`SSM_KMS_KEY_ID` so the account's identifiers stay out of this public repo.
Fill them in at deploy time:

```sh
ACCOUNT_ID=$(aws sts get-caller-identity --query Account --output text)
SSM_KMS_KEY_ID=$(aws kms describe-key --key-id alias/aws/ssm --query KeyMetadata.KeyId --output text)
sed -e "s/ACCOUNT_ID/$ACCOUNT_ID/g" -e "s/SSM_KMS_KEY_ID/$SSM_KMS_KEY_ID/g" \
  infra/lambda-permissions-policy.json > build/lambda-permissions-policy.json

aws iam create-role --role-name mediashelf-api-lambda \
  --assume-role-policy-document file://infra/lambda-trust-policy.json
aws iam put-role-policy --role-name mediashelf-api-lambda \
  --policy-name mediashelf-api-least-privilege \
  --policy-document file://build/lambda-permissions-policy.json
```

The role can only: read `/mediashelf/prod/*` parameters, decrypt with the
`aws/ssm` key when the request comes through Parameter Store, and write to its
own CloudWatch log group.

## 3. Function

```sh
aws lambda create-function --function-name mediashelf-api \
  --runtime python3.13 --architectures arm64 --handler handler.lambda_handler \
  --role arn:aws:iam::$ACCOUNT_ID:role/mediashelf-api-lambda \
  --zip-file fileb://build/mediashelf-api.zip --memory-size 256 --timeout 10 \
  --environment 'Variables={DATABASE_URL_PARAM=/mediashelf/prod/database-url,COVERS_BASE_URL=https://mediashelf-covers-jdhtwo.s3.us-east-2.amazonaws.com}'
```

(Build the zip first with the packaging steps in `infra/update_lambda.sh`.)

## 4. Public function URL with CORS

```sh
aws lambda create-function-url-config --function-name mediashelf-api --auth-type NONE \
  --cors 'AllowOrigins=https://danharding.link,http://localhost:5500,http://127.0.0.1:5500,http://localhost:8000,AllowMethods=GET,MaxAge=86400'
# Function URLs need both permissions; the second is limited to calls made through the URL.
aws lambda add-permission --function-name mediashelf-api --statement-id PublicFunctionUrl \
  --action lambda:InvokeFunctionUrl --principal '*' --function-url-auth-type NONE
aws lambda add-permission --function-name mediashelf-api --statement-id PublicInvokeViaFunctionUrlOnly \
  --action lambda:InvokeFunction --principal '*' --invoked-via-function-url
```

## 5. Cover images bucket

Bucket `mediashelf-covers-jdhtwo` (us-east-2). Objects are private by default;
the bucket policy (`infra/covers-bucket-policy.json`) makes only `covers/*`
publicly readable, and refuses any request not made over HTTPS. ACLs stay
disabled (BucketOwnerEnforced) and blocked; default encryption is SSE-S3.

```sh
aws s3api create-bucket --bucket mediashelf-covers-jdhtwo --region us-east-2 \
  --create-bucket-configuration LocationConstraint=us-east-2
# Keep ACLs blocked, but allow the public bucket policy.
aws s3api put-public-access-block --bucket mediashelf-covers-jdhtwo \
  --public-access-block-configuration BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=false,RestrictPublicBuckets=false
aws s3api put-bucket-policy --bucket mediashelf-covers-jdhtwo \
  --policy file://infra/covers-bucket-policy.json
```

Covers are uploaded as `covers/<item id>.<ext>` with
`Cache-Control: public, max-age=31536000, immutable`. The API turns each stored
key into a full address using the function's `COVERS_BASE_URL` setting, so a
CDN (CloudFront) can be put in front later by changing only that setting.
