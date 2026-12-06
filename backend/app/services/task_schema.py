from typing import Literal
from uuid import UUID

from jsonschema import Draft202012Validator
from pydantic import BaseModel, ConfigDict, Field, model_validator


SupportedLanguage = Literal["python", "node", "java", "go"]


class EvidenceSymbol(BaseModel):
    model_config = ConfigDict(extra="allow")

    name: str = Field(min_length=1)
    kind: str = Field(min_length=1)
    line: int = Field(ge=1)
    end_line: int = Field(ge=1)


class EvidenceDetail(BaseModel):
    model_config = ConfigDict(extra="allow")

    path: str = Field(min_length=1)
    reason: str = ""
    symbols: list[EvidenceSymbol] = Field(default_factory=list)


class RepositoryIdentity(BaseModel):
    model_config = ConfigDict(extra="allow")

    version: str = Field(min_length=1)
    snapshot_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    project_root: str = Field(min_length=1)
    language: SupportedLanguage


class RuntimeInfo(BaseModel):
    model_config = ConfigDict(extra="allow")

    language: SupportedLanguage
    project_root: str = Field(min_length=1)
    version: str = Field(min_length=1)
    framework: str = Field(min_length=1)
    dependencies: list[str] = Field(default_factory=list)


class TaskDescription(BaseModel):
    model_config = ConfigDict(extra="allow")

    title: str = Field(min_length=1)
    summary: str = Field(min_length=1)
    problem_statement: str | None = None
    difficulty: Literal["Easy", "Medium", "Hard"]
    requirements: list[str] = Field(min_length=1)
    acceptance_criteria: list[str] = Field(min_length=1)
    evidence: list[str] = Field(min_length=1)
    evidence_details: list[EvidenceDetail] = Field(default_factory=list)
    expected_implementation_changes: list[str] = Field(default_factory=list)
    testability: str = ""
    existing_behavior_check: str = ""
    distinctive_angle: str = ""


class ImplementationInfo(BaseModel):
    model_config = ConfigDict(
        extra="allow",
        json_schema_extra={
            "anyOf": [
                {
                    "required": ["patch_file"],
                    "properties": {
                        "patch_file": {"type": "string", "minLength": 1}
                    },
                },
                {
                    "required": ["reference_patch"],
                    "properties": {
                        "reference_patch": {"type": "string", "minLength": 1}
                    },
                },
            ]
        },
    )

    patch_file: str | None = None
    reference_patch: str | None = None
    affected_files: list[str] = Field(min_length=1)

    @model_validator(mode="after")
    def require_patch_reference(self):
        if not self.patch_file and not self.reference_patch:
            raise ValueError("implementation must reference the reference patch.")
        return self


class TestInfo(BaseModel):
    model_config = ConfigDict(
        extra="allow",
        json_schema_extra={
            "allOf": [
                {
                    "if": {
                        "required": ["feature_code"],
                        "properties": {
                            "feature_code": {"type": "string", "minLength": 1}
                        },
                    },
                    "then": {
                        "required": ["regression_code"],
                        "properties": {
                            "regression_code": {"type": "string", "minLength": 1}
                        },
                    },
                },
                {
                    "if": {
                        "required": ["regression_code"],
                        "properties": {
                            "regression_code": {"type": "string", "minLength": 1}
                        },
                    },
                    "then": {
                        "required": ["feature_code"],
                        "properties": {
                            "feature_code": {"type": "string", "minLength": 1}
                        },
                    },
                },
            ]
        },
    )

    feature_files: list[str] = Field(min_length=1)
    regression_files: list[str] = Field(min_length=1)
    feature_code: str | None = None
    regression_code: str | None = None
    commands: list[str] = Field(min_length=1)
    strategy: str | None = None

    @model_validator(mode="after")
    def require_test_source_or_export_references(self):
        if bool(self.feature_code) != bool(self.regression_code):
            raise ValueError("Feature and regression test source must be supplied together.")
        return self


class ValidationInfo(BaseModel):
    model_config = ConfigDict(extra="allow")

    status: Literal["passed"]
    score: int = Field(ge=0, le=100)
    report_file: str


class CodeForgeTaskPackage(BaseModel):
    model_config = ConfigDict(
        extra="allow",
        json_schema_extra={
            "allOf": [
                {
                    "anyOf": [
                        {
                            "required": ["reference_patch"],
                            "properties": {
                                "reference_patch": {
                                    "type": "string",
                                    "minLength": 1,
                                }
                            },
                        },
                        {
                            "required": ["implementation"],
                            "properties": {
                                "implementation": {
                                    "type": "object",
                                    "required": ["reference_patch"],
                                    "properties": {
                                        "reference_patch": {
                                            "type": "string",
                                            "minLength": 1,
                                        }
                                    },
                                }
                            },
                        },
                    ]
                }
            ]
        },
    )

    schema_version: Literal["codeforge.task.v1"]
    interface_version: Literal["codeforge.task.v1"] | None = None
    task_id: UUID
    repository: RepositoryIdentity
    runtime: RuntimeInfo
    task: TaskDescription
    implementation: ImplementationInfo
    tests: TestInfo
    reference_patch: str | None = None
    model: str | None = None
    validation: ValidationInfo | None = None

    @model_validator(mode="after")
    def require_patch_source(self):
        if not self.reference_patch and not self.implementation.reference_patch:
            raise ValueError("Task package must include or reference a reference patch.")
        return self


TASK_PACKAGE_JSON_SCHEMA = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    **CodeForgeTaskPackage.model_json_schema(
        mode="validation",
        ref_template="#/$defs/{model}",
    ),
}


def validate_task_package(task_package: dict):
    normalized = CodeForgeTaskPackage.model_validate(task_package).model_dump(
        mode="json",
        exclude_none=True,
    )
    errors = sorted(
        Draft202012Validator(TASK_PACKAGE_JSON_SCHEMA).iter_errors(normalized),
        key=lambda error: list(error.absolute_path),
    )
    if errors:
        raise ValueError(
            "Task package does not match the codeforge.task.v1 JSON Schema: "
            + errors[0].message
        )
    return normalized
