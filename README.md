# Serverless Resume REST API on AWS

A production-ready, cloud-native Serverless REST API that serves structured professional resume data via **Amazon API Gateway**, **AWS Lambda (Python 3.12)**, and **Amazon DynamoDB**, complete with API Key authentication, Usage Plan rate-limiting/throttling, resilient offline fallback, and a FastAPI/Uvicorn local emulation harness.

---

## Architecture Overview

```text
+-------------------+       x-api-key        +----------------------+      Proxy Event      +-------------------+     Query / Scan     +-------------------+
|   Client / CLI    | ---------------------> |  Amazon API Gateway  | ---------------------> |    AWS Lambda     | -------------------> |  Amazon DynamoDB  |
|  (curl / client)  | <--------------------- |  (Prod + Usage Plan) | <--------------------- | (lambda/app.py)   | <------------------- |   (ResumeTable)   |
+-------------------+      JSON + CORS       +----------------------+     JSON Response      +-------------------+                      +-------------------+
                                                                                                       |
                                                                                                       | Resilient Fallback (Offline / No Creds)
                                                                                                       v
                                                                                             +-------------------+
                                                                                             | data/resume.json  |
                                                                                             +-------------------+
```

1. **Client** sends HTTPS `GET` requests with an `x-api-key` header (except `/health`, which is public in the local emulator).
2. **Amazon API Gateway** validates the API key, enforces Usage Plan throttling and monthly quotas, and forwards an API Gateway Proxy Integration event to AWS Lambda.
3. **AWS Lambda (`lambda/app.py`)** routes the request, queries `ResumeTable` in Amazon DynamoDB by `section` partition key (or scans for `/resume`), strips internal DynamoDB keys, and returns standardized CORS-enabled JSON responses.
4. **Resilient Fallback**: When AWS credentials or a DynamoDB endpoint are unavailable (e.g., offline development or CI), Lambda seamlessly falls back to `data/resume.json`.

### DynamoDB Single-Table Key Design

| Attribute | Key Type | Type | Example Values |
| :--- | :--- | :--- | :--- |
| `section` | Partition Key (`HASH`) | String (`S`) | `INFO`, `EXPERIENCE`, `EDUCATION`, `SKILLS` |
| `item_id` | Sort Key (`RANGE`) | String (`S`) | `profile`, `job_1`, `edu_1`, `tech_skills` |

---

## Security & Rate Limiting

- **API Key Authentication**: All resume endpoints require the `x-api-key` HTTP header. Missing or invalid keys are rejected with `403 Forbidden`.
  - Default local emulator test key: `test-dev-key-12345` (configurable via `LOCAL_API_KEY`).
- **API Gateway Usage Plan (`ResumeUsagePlan`)**:
  - **Throttle Rate Limit**: `5` requests/second
  - **Throttle Burst Limit**: `10` requests
  - **Monthly Quota**: `1,000` requests/month
- **CORS**: Standard headers (`Access-Control-Allow-Origin: *`, `GET,OPTIONS`) are returned across responses.

---

## API Specification

Base URL (Local): `http://127.0.0.1:8000`
Base URL (AWS Prod): `https://<api-id>.execute-api.<region>.amazonaws.com/Prod`

### Endpoints

| Method | Endpoint | Auth (`x-api-key`) | DynamoDB Partition Key | Description |
| :--- | :--- | :--- | :--- | :--- |
| `GET` | `/info` | Required | `INFO` | Personal contact details, links, and executive summary |
| `GET` | `/experience` | Required | `EXPERIENCE` | Ordered list of professional roles and highlights |
| `GET` | `/education` | Required | `EDUCATION` | Academic degrees, institutions, years, and honors |
| `GET` | `/skills` | Required | `SKILLS` | Categorized languages, cloud services, frameworks, and certifications |
| `GET` | `/resume` | Required | All sections | Complete aggregated resume payload |
| `GET` | `/health` | Public (local) / API Key (AWS) | `INFO` (probe) | Service health check and active data source (`dynamodb` or `local_json`) |

### Request Headers

```http
Accept: application/json
x-api-key: test-dev-key-12345
```

### Sample `curl` Commands

```bash
# Public health check (local emulator)
curl -s http://127.0.0.1:8000/health

# Fetch personal summary (requires API key)
curl -s -H "x-api-key: test-dev-key-12345" http://127.0.0.1:8000/info

# Fetch work experience
curl -s -H "x-api-key: test-dev-key-12345" http://127.0.0.1:8000/experience

# Fetch education history
curl -s -H "x-api-key: test-dev-key-12345" http://127.0.0.1:8000/education

# Fetch categorized skills
curl -s -H "x-api-key: test-dev-key-12345" http://127.0.0.1:8000/skills

# Fetch complete resume payload
curl -s -H "x-api-key: test-dev-key-12345" http://127.0.0.1:8000/resume
```

### Example JSON Responses

**`GET /info` (`200 OK`)**

```json
{
  "name": "Elena Vance",
  "title": "Senior Cloud Solutions Architect",
  "email": "elena.vance@cloudcraft.example.com",
  "location": "Seattle, WA",
  "linkedin": "https://www.linkedin.com/in/elenavance-cloud",
  "github": "https://github.com/elenavance-aws",
  "summary": "AWS-certified Senior Cloud Solutions Architect with 9+ years of experience designing high-throughput, event-driven serverless platforms, multi-region DynamoDB architectures, and zero-trust API ecosystems. Proven track record reducing infrastructure TCO by 45%+ while achieving 99.99% availability across mission-critical financial and SaaS workloads."
}
```

**`GET /skills` (`200 OK`)**

```json
{
  "languages": ["Python", "TypeScript", "SQL", "Bash", "Go"],
  "cloud": [
    "AWS Lambda",
    "Amazon API Gateway",
    "Amazon DynamoDB",
    "AWS CloudFormation / SAM",
    "Amazon EventBridge",
    "AWS Step Functions",
    "Amazon S3",
    "AWS IAM & KMS",
    "Amazon CloudWatch"
  ],
  "frameworks": ["FastAPI", "Pydantic", "Boto3", "Pytest", "AWS Powertools for Lambda"],
  "certifications": [
    "AWS Certified Solutions Architect - Professional",
    "AWS Certified DevOps Engineer - Professional",
    "AWS Certified Security - Specialty",
    "AWS Certified Database - Specialty"
  ]
}
```

**Missing / Invalid API Key (`403 Forbidden`)**

```json
{
  "message": "Forbidden - Missing or invalid API key"
}
```

**Unknown Route (`404 Not Found`)**

```json
{
  "error": "Not Found",
  "message": "Route 'GET /nonexistent' not found.",
  "supported_endpoints": [
    "GET /resume",
    "GET /info",
    "GET /experience",
    "GET /education",
    "GET /skills",
    "GET /health"
  ]
}
```

---

## Deployment Guide (AWS Cloud)

Prerequisites: [AWS CLI](https://aws.amazon.com/cli/) configured with target credentials and [AWS SAM CLI](https://docs.aws.amazon.com/serverless-application-model/latest/developerguide/install-sam-cli.html) installed.

1. **Build the SAM application** (from the branch/merged repository containing `template.yaml`):

   ```bash
   sam build
   ```

2. **Deploy interactively to AWS**:

   ```bash
   sam deploy --guided
   ```

   Follow the prompts to select your stack name, AWS region, and confirm IAM role creation. Once complete, note the `ApiUrl`, `ApiKeyId`, and `DynamoDBTableName` CloudFormation outputs.

3. **Seed Amazon DynamoDB (`ResumeTable`)**:

   ```bash
   python scripts/seed_dynamodb.py --table-name ResumeTable --region us-east-1
   ```

4. **Retrieve your provisioned API Key value** and test the deployed endpoint:

   ```bash
   aws apigateway get-api-key --api-key <ApiKeyId> --include-value --query "value" --output text
   curl -s -H "x-api-key: <API_KEY_VALUE>" https://<api-id>.execute-api.<region>.amazonaws.com/Prod/resume
   ```

---

## Local Offline Testing

1. **Install Python dependencies**:

   ```bash
   pip install -r requirements.txt
   ```

2. **Generate offline normalized DynamoDB records** (optional verification):

   ```bash
   python scripts/seed_dynamodb.py --offline
   ```

3. **Run the automated `pytest` suite**:

   ```bash
   pytest tests/ -v
   ```

4. **Run the one-click end-to-end local runner**:

   ```bash
   python run_local_test.py
   ```

5. **Run the interactive local API Gateway + Lambda emulator**:

   ```bash
   python local_server.py
   ```

   The server binds to `http://127.0.0.1:8000` by default (use `--host` and `--port` to customize).

---

## Project Directory Tree

```text
serverless-resume-api-aws/
├── .gitattributes
├── .gitignore
├── README.md
├── local_server.py            # FastAPI/Uvicorn API Gateway + API Key emulator
├── requirements.txt           # Python runtime and test dependencies
├── run_local_test.py          # One-click local server + endpoint verification runner
├── data/
│   ├── dynamodb_records.json  # Normalized offline DynamoDB item backup
│   └── resume.json            # Source resume dataset & offline Lambda fallback
├── lambda/
│   └── app.py                 # AWS Lambda proxy handler + DynamoDB/JSON retrieval
├── scripts/
│   └── seed_dynamodb.py       # DynamoDB table creation & batch seeder (--offline supported)
└── tests/
    └── test_api.py            # Pytest integration tests (auth, routes, payloads, 404)
```
