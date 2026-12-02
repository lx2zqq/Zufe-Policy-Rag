"""统一错误类型与 FastAPI 异常处理器。"""

import logging
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

logger = logging.getLogger(__name__)

_STATUS_DEFAULT_CODES = {
    400: "BAD_REQUEST",
    401: "UNAUTHORIZED",
    403: "FORBIDDEN",
    404: "NOT_FOUND",
    409: "CONFLICT",
    422: "VALIDATION_ERROR",
    429: "TOO_MANY_REQUESTS",
    500: "INTERNAL_ERROR",
}

_STATUS_DEFAULT_MESSAGES = {
    400: "请求参数有误",
    401: "请先登录后再访问",
    403: "没有权限执行该操作",
    404: "请求的资源不存在",
    409: "资源状态冲突",
    422: "请求参数校验失败",
    429: "请求过于频繁，请稍后再试",
    500: "服务器内部错误",
}

_VALIDATION_MESSAGES = {
    "missing": "缺少必填字段",
    "string_too_short": "长度过短",
    "string_too_long": "长度超出限制",
    "string_pattern_mismatch": "格式不正确",
    "value_error": "字段取值不合法",
    "int_parsing": "必须为整数",
    "float_parsing": "必须为数字",
    "bool_parsing": "必须为布尔值",
    "json_invalid": "JSON 格式错误",
    "extra_forbidden": "不允许该字段",
    "literal_error": "取值不在允许范围内",
    "enum": "取值不在允许范围内",
}


def _localize_validation_error(error: dict[str, Any]) -> dict[str, str]:
    """将 Pydantic 字段错误转换为中文，避免直接暴露英文提示。"""

    location = [str(part) for part in error.get("loc", ()) if part != "body"]
    field = ".".join(location) or "请求体"
    error_type = str(error.get("type", ""))
    message = _VALIDATION_MESSAGES.get(error_type, "字段校验未通过")
    return {"field": field, "message": message}


class AppError(Exception):
    """业务异常，响应体始终遵循 {code, message, detail} 契约。"""

    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        detail: Any = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.detail = detail
        self.headers = headers


def _error_content(code: str, message: str, detail: Any = None) -> dict[str, Any]:
    return {"code": code, "message": message, "detail": detail}


def register_exception_handlers(app: FastAPI) -> None:
    """注册统一错误响应处理器。"""

    @app.exception_handler(AppError)
    async def handle_app_error(_: Request, exc: AppError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content=_error_content(exc.code, exc.message, exc.detail),
            headers=exc.headers,
        )

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_error(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        if isinstance(exc.detail, dict):
            code = str(exc.detail.get("code") or _STATUS_DEFAULT_CODES.get(exc.status_code, "HTTP_ERROR"))
            message = str(exc.detail.get("message") or _STATUS_DEFAULT_MESSAGES.get(exc.status_code, "请求失败"))
            detail: Any = exc.detail.get("detail")
        else:
            code = _STATUS_DEFAULT_CODES.get(exc.status_code, "HTTP_ERROR")
            message = _STATUS_DEFAULT_MESSAGES.get(exc.status_code, str(exc.detail))
            detail = None
        return JSONResponse(
            status_code=exc.status_code,
            content=_error_content(code, message, detail),
            headers=exc.headers,
        )

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        return JSONResponse(
            status_code=422,
            content=_error_content(
                "VALIDATION_ERROR",
                "请求参数校验失败",
                [_localize_validation_error(error) for error in exc.errors()],
            ),
        )

    @app.exception_handler(Exception)
    async def handle_unexpected_error(request: Request, exc: Exception) -> JSONResponse:
        # 生产环境不向客户端暴露堆栈，详细错误由日志系统记录。
        logger.exception(
            "未处理异常：%s %s",
            request.method,
            request.url.path,
        )
        return JSONResponse(
            status_code=500,
            content=_error_content("INTERNAL_ERROR", "服务器内部错误，请稍后重试", None),
        )
