"""业务数据库原生异步会话；Checkpoint 由 LangGraph 独立管理。"""

from contextlib import asynccontextmanager
from pathlib import Path

from sqlalchemy import inspect, text
from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from .config import Settings
from .model.case import Base


class Database:
    def __init__(self, settings: Settings | Path):
        # 文件引擎只供隔离测试使用，正式服务始终传入 Settings 并连接 MySQL。
        if isinstance(settings, Path):
            settings.parent.mkdir(parents=True, exist_ok=True)
            url = URL.create("sqlite+aiosqlite", database=str(settings.resolve()))
            options = {"connect_args": {"timeout": 30}}
        else:
            if (
                not settings.business_mysql_user
                or not settings.business_mysql_password
                or settings.business_mysql_user == "root"
            ):
                raise ValueError("必须配置独立的非 root 业务数据库账号")
            if settings.business_mysql_database == settings.legal_mysql_database:
                raise ValueError("业务数据库不得与法律父文档数据库混用")
            if settings.business_mysql_user == settings.legal_mysql_user:
                raise ValueError("业务数据库必须使用独立应用账号")
            url = URL.create(
                "mysql+asyncmy",
                username=settings.business_mysql_user,
                password=settings.business_mysql_password,
                host=settings.legal_mysql_host,
                port=settings.legal_mysql_port,
                database=settings.business_mysql_database,
                query={"charset": "utf8mb4"},
            )
            options = {
                "pool_size": settings.business_mysql_pool_size,
                "max_overflow": 0,
                "pool_pre_ping": True,
                "pool_recycle": 1800,
                "pool_timeout": 30,
            }
        self.engine = create_async_engine(url, hide_parameters=True, **options)
        self.session_factory = async_sessionmaker(self.engine, expire_on_commit=False)

    async def initialize(self):
        async with self.engine.begin() as conn:
            if self.engine.dialect.name == "sqlite":
                await conn.run_sync(Base.metadata.create_all)
            else:
                # DDL 仅由部署/迁移命令执行，运行账号只需 CRUD 权限。
                tables = await conn.run_sync(
                    lambda c: set(inspect(c).get_table_names())
                )
                if not set(Base.metadata.tables) <= tables:
                    raise RuntimeError("业务数据库尚未迁移，请先执行 migrate_business")
                await conn.execute(text("SELECT 1"))

    @asynccontextmanager
    async def session(self):
        async with self.session_factory() as session:
            async with session.begin():
                yield session

    def insert_ignore(self, model, values, key):
        if self.engine.dialect.name == "mysql":
            from sqlalchemy.dialects.mysql import insert

            statement = insert(model).values(**values)
            return statement.on_duplicate_key_update(
                **{key: getattr(statement.inserted, key)}
            )
        from sqlalchemy.dialects.sqlite import insert

        return (
            insert(model).values(**values).on_conflict_do_nothing(index_elements=[key])
        )
