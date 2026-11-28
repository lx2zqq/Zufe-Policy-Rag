-- 数据库首次初始化时启用 pgvector 扩展。
-- Alembic 初始迁移中也会执行同样的幂等操作，二者互为兜底。
CREATE EXTENSION IF NOT EXISTS vector;
