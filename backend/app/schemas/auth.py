"""认证相关请求与响应模型。"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.core.security import MAX_PASSWORD_BYTES
from app.schemas.grade import normalize_and_validate_grade


class RegisterRequest(BaseModel):
    username: str = Field(min_length=3, max_length=50, pattern=r"^[a-zA-Z0-9_]+$")
    password: str = Field(min_length=8, max_length=72)
    grade: str | None = Field(default=None)
    student_type: str = Field(default="本科生", min_length=1, max_length=20)

    @field_validator("grade", mode="before")
    @classmethod
    def validate_grade(cls, value: object) -> str | None:
        return normalize_and_validate_grade(value)

    @field_validator("username")
    @classmethod
    def normalize_username(cls, value: str) -> str:
        return value.strip()

    @field_validator("password")
    @classmethod
    def check_password_bytes(cls, value: str) -> str:
        if len(value.encode("utf-8")) > MAX_PASSWORD_BYTES:
            raise ValueError("密码过长，请控制在 32 个字符以内")
        return value

    @field_validator("student_type")
    @classmethod
    def normalize_student_type(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("学生类别不能为空")
        return normalized


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=50)
    password: str = Field(min_length=1, max_length=72)

    @field_validator("username")
    @classmethod
    def normalize_username(cls, value: str) -> str:
        return value.strip()


class UserPublic(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    username: str
    role: Literal["student", "admin"]
    grade: str | None
    student_type: str
    is_active: bool
    created_at: datetime


class ProfileUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    grade: str | None = Field(default=None)
    student_type: str | None = Field(default=None, min_length=1, max_length=20)

    @field_validator("grade", mode="before")
    @classmethod
    def validate_grade(cls, value: object) -> str | None:
        return normalize_and_validate_grade(value)

    @field_validator("student_type")
    @classmethod
    def normalize_student_type(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        if not normalized:
            raise ValueError("学生类别不能为空")
        return normalized

    @model_validator(mode="after")
    def require_change(self) -> ProfileUpdateRequest:
        if not self.model_fields_set:
            raise ValueError("至少提供一个待修改字段")
        if "student_type" in self.model_fields_set and self.student_type is None:
            raise ValueError("学生类别不能为空")
        return self


class ChangePasswordRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    current_password: str = Field(min_length=1, max_length=72)
    new_password: str = Field(min_length=8, max_length=72)

    @field_validator("new_password")
    @classmethod
    def check_password_bytes(cls, value: str) -> str:
        if len(value.encode("utf-8")) > MAX_PASSWORD_BYTES:
            raise ValueError("密码过长，请控制在 32 个字符以内")
        return value

    @model_validator(mode="after")
    def ensure_password_changed(self) -> ChangePasswordRequest:
        if self.new_password == self.current_password:
            raise ValueError("新密码不能与当前密码相同")
        return self


class PasswordChangeResponse(BaseModel):
    message: str
    # 改密后旧 token 立即失效，同时签发携带新 token_version 的凭证供前端无缝续期。
    access_token: str | None = None
    token_type: Literal["bearer"] = "bearer"
    expires_in: int | None = None


class AuthResponse(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_in: int
    user: UserPublic
