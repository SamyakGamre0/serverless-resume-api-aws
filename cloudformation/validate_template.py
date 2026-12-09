"""Validate YAML syntax and AWS SAM / CloudFormation resource declarations for template.yaml."""

from __future__ import annotations

import argparse
from pathlib import Path
import sys
from typing import Any

import yaml

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_TEMPLATE_PATH = PROJECT_ROOT / "template.yaml"

CFN_INTRINSIC_TAGS = (
    "And",
    "Base64",
    "Cidr",
    "Condition",
    "Equals",
    "FindInMap",
    "GetAZs",
    "GetAtt",
    "If",
    "ImportValue",
    "Join",
    "Not",
    "Or",
    "Ref",
    "Select",
    "Split",
    "Sub",
    "Transform",
)


class CloudFormationSafeLoader(yaml.SafeLoader):
    """YAML SafeLoader extended to parse CloudFormation short-form intrinsic tags."""


def _cfn_tag_constructor(loader: yaml.SafeLoader, tag_suffix: str, node: yaml.Node) -> dict[str, Any]:
    if isinstance(node, yaml.ScalarNode):
        value: Any = loader.construct_scalar(node)
    elif isinstance(node, yaml.SequenceNode):
        value = loader.construct_sequence(node, deep=True)
    elif isinstance(node, yaml.MappingNode):
        value = loader.construct_mapping(node, deep=True)
    else:
        raise yaml.constructor.ConstructorError(
            None, None, f"Unsupported YAML node type for !{tag_suffix}", node.start_mark
        )
    key = "Ref" if tag_suffix == "Ref" else f"Fn::{tag_suffix}"
    return {key: value}


for _tag in CFN_INTRINSIC_TAGS:
    CloudFormationSafeLoader.add_constructor(
        f"!{_tag}",
        lambda loader, node, tag_name=_tag: _cfn_tag_constructor(loader, tag_name, node),
    )


def load_template(template_path: Path) -> dict[str, Any]:
    """Parse the SAM/CloudFormation YAML file and verify it yields a mapping."""
    with template_path.open("r", encoding="utf-8") as fh:
        parsed = yaml.load(fh, Loader=CloudFormationSafeLoader)
    if not isinstance(parsed, dict):
        raise ValueError(f"Template root must be a YAML mapping, got {type(parsed).__name__}")
    return parsed


def validate_template(template: dict[str, Any]) -> list[str]:
    """Validate SAM metadata, resource properties, references, and outputs."""
    errors: list[str] = []

    if template.get("AWSTemplateFormatVersion") != "2010-09-09":
        errors.append("AWSTemplateFormatVersion must be '2010-09-09'.")
    if template.get("Transform") != "AWS::Serverless-2016-10-31":
        errors.append("Transform must be 'AWS::Serverless-2016-10-31'.")
    if not isinstance(template.get("Description"), str) or not template["Description"].strip():
        errors.append("Template Description must be a non-empty string.")

    resources = template.get("Resources")
    if not isinstance(resources, dict):
        return [*errors, "Resources section must be a mapping."]

    expected_types = {
        "ResumeDynamoDBTable": "AWS::DynamoDB::Table",
        "ResumeApi": "AWS::Serverless::Api",
        "ResumeUsagePlan": "AWS::ApiGateway::UsagePlan",
        "ResumeApiKey": "AWS::ApiGateway::ApiKey",
        "ResumeUsagePlanKey": "AWS::ApiGateway::UsagePlanKey",
        "ResumeFunction": "AWS::Serverless::Function",
    }
    for logical_id, expected_type in expected_types.items():
        resource = resources.get(logical_id)
        if not isinstance(resource, dict):
            errors.append(f"Missing required resource '{logical_id}'.")
            continue
        actual_type = resource.get("Type")
        if actual_type != expected_type:
            errors.append(f"Resource '{logical_id}' has Type '{actual_type}', expected '{expected_type}'.")

    # Validate DynamoDB table schema & billing mode
    ddb_props = resources.get("ResumeDynamoDBTable", {}).get("Properties", {})
    if ddb_props.get("TableName") != "ResumeTable":
        errors.append("ResumeDynamoDBTable TableName must be 'ResumeTable'.")
    if ddb_props.get("BillingMode") != "PAY_PER_REQUEST":
        errors.append("ResumeDynamoDBTable BillingMode must be 'PAY_PER_REQUEST'.")
    expected_attrs = [
        {"AttributeName": "section", "AttributeType": "S"},
        {"AttributeName": "item_id", "AttributeType": "S"},
    ]
    if ddb_props.get("AttributeDefinitions") != expected_attrs:
        errors.append("ResumeDynamoDBTable AttributeDefinitions must define section (S) and item_id (S).")
    expected_keys = [
        {"AttributeName": "section", "KeyType": "HASH"},
        {"AttributeName": "item_id", "KeyType": "RANGE"},
    ]
    if ddb_props.get("KeySchema") != expected_keys:
        errors.append("ResumeDynamoDBTable KeySchema must define section (HASH) and item_id (RANGE).")

    # Validate API Gateway stage and API key enforcement
    api_props = resources.get("ResumeApi", {}).get("Properties", {})
    if api_props.get("StageName") != "Prod":
        errors.append("ResumeApi StageName must be 'Prod'.")
    if api_props.get("Auth", {}).get("ApiKeyRequired") is not True:
        errors.append("ResumeApi Auth.ApiKeyRequired must be true.")

    # Validate Usage Plan & API Key association
    usage_props = resources.get("ResumeUsagePlan", {}).get("Properties", {})
    if usage_props.get("Throttle") != {"RateLimit": 5, "BurstLimit": 10}:
        errors.append("ResumeUsagePlan Throttle must set RateLimit=5 and BurstLimit=10.")
    if usage_props.get("Quota") != {"Limit": 1000, "Period": "MONTH"}:
        errors.append("ResumeUsagePlan Quota must set Limit=1000 and Period=MONTH.")
    api_stages = usage_props.get("ApiStages", [])
    if not any(
        stage.get("ApiId") == {"Ref": "ResumeApi"} and stage.get("Stage") == "Prod"
        for stage in api_stages
        if isinstance(stage, dict)
    ):
        errors.append("ResumeUsagePlan ApiStages must reference ResumeApi stage 'Prod'.")

    plan_key_props = resources.get("ResumeUsagePlanKey", {}).get("Properties", {})
    if plan_key_props.get("KeyId") != {"Ref": "ResumeApiKey"}:
        errors.append("ResumeUsagePlanKey KeyId must reference ResumeApiKey.")
    if plan_key_props.get("UsagePlanId") != {"Ref": "ResumeUsagePlan"}:
        errors.append("ResumeUsagePlanKey UsagePlanId must reference ResumeUsagePlan.")
    if plan_key_props.get("KeyType") != "API_KEY":
        errors.append("ResumeUsagePlanKey KeyType must be 'API_KEY'.")

    # Validate Lambda function configuration & routes
    fn_props = resources.get("ResumeFunction", {}).get("Properties", {})
    if fn_props.get("Runtime") != "python3.12":
        errors.append("ResumeFunction Runtime must be 'python3.12'.")
    if fn_props.get("Handler") != "lambda/app.lambda_handler":
        errors.append("ResumeFunction Handler must be 'lambda/app.lambda_handler'.")
    if fn_props.get("MemorySize") != 256:
        errors.append("ResumeFunction MemorySize must be 256.")
    if fn_props.get("Timeout") != 10:
        errors.append("ResumeFunction Timeout must be 10.")

    policies = fn_props.get("Policies", [])
    has_ddb_read = any(
        isinstance(p, dict)
        and p.get("DynamoDBReadPolicy", {}).get("TableName") == {"Ref": "ResumeDynamoDBTable"}
        for p in policies
    )
    if not has_ddb_read:
        errors.append("ResumeFunction Policies must include DynamoDBReadPolicy for ResumeDynamoDBTable.")

    env_vars = fn_props.get("Environment", {}).get("Variables", {})
    if env_vars.get("TABLE_NAME") != {"Ref": "ResumeDynamoDBTable"}:
        errors.append("ResumeFunction Environment.Variables.TABLE_NAME must reference ResumeDynamoDBTable.")

    events = fn_props.get("Events", {})
    expected_paths = {"/resume", "/info", "/experience", "/education", "/skills", "/health"}
    configured_paths: set[str] = set()
    for event_name, event_cfg in events.items():
        if not isinstance(event_cfg, dict) or event_cfg.get("Type") != "Api":
            errors.append(f"ResumeFunction Event '{event_name}' must have Type 'Api'.")
            continue
        ev_props = event_cfg.get("Properties", {})
        if ev_props.get("RestApiId") != {"Ref": "ResumeApi"}:
            errors.append(f"Event '{event_name}' RestApiId must reference ResumeApi.")
        if str(ev_props.get("Method", "")).lower() != "get":
            errors.append(f"Event '{event_name}' Method must be 'get'.")
        path = ev_props.get("Path")
        if isinstance(path, str):
            configured_paths.add(path)

    missing_paths = sorted(expected_paths - configured_paths)
    if missing_paths:
        errors.append(f"ResumeFunction missing API Gateway event paths: {', '.join(missing_paths)}.")

    # Validate Outputs
    outputs = template.get("Outputs")
    if not isinstance(outputs, dict):
        errors.append("Outputs section must be a mapping.")
    else:
        for required_output in ("ApiUrl", "ApiKeyId", "DynamoDBTableName"):
            if required_output not in outputs or "Value" not in outputs[required_output]:
                errors.append(f"Missing required Output '{required_output}' with Value.")
        if outputs.get("ApiKeyId", {}).get("Value") != {"Ref": "ResumeApiKey"}:
            errors.append("Output 'ApiKeyId' must reference ResumeApiKey.")
        if outputs.get("DynamoDBTableName", {}).get("Value") != {"Ref": "ResumeDynamoDBTable"}:
            errors.append("Output 'DynamoDBTableName' must reference ResumeDynamoDBTable.")

    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate AWS SAM template.yaml syntax and resources.")
    parser.add_argument(
        "--template",
        type=Path,
        default=DEFAULT_TEMPLATE_PATH,
        help=f"Path to SAM/CloudFormation template (default: {DEFAULT_TEMPLATE_PATH})",
    )
    args = parser.parse_args(argv)

    try:
        template = load_template(args.template)
    except (OSError, yaml.YAMLError, ValueError) as exc:
        print(f"[FAILED] YAML parsing error in {args.template}: {exc}", file=sys.stderr)
        return 1

    errors = validate_template(template)
    if errors:
        print(f"[FAILED] Template validation found {len(errors)} issue(s):", file=sys.stderr)
        for err in errors:
            print(f"  - {err}", file=sys.stderr)
        return 1

    resource_names = ", ".join(template["Resources"].keys())
    output_names = ", ".join(template["Outputs"].keys())
    print(f"[PASSED] '{args.template}' is valid AWS SAM YAML.")
    print(f"  Resources ({len(template['Resources'])}): {resource_names}")
    print(f"  Outputs ({len(template['Outputs'])}): {output_names}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
