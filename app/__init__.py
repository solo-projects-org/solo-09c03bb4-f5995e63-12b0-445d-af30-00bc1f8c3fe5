"""应用包。

两种运行方式下的导入约定：
- `python -m flask --app app.app`（仓库根目录）：`import app.app` 需要包，
  此处把应用模块的公开对象转发出来，使 `from app import PRESETS, app` 也可用；
- 从 `app/` 目录直接运行（`python -m unittest`、容器内 WORKDIR=/app）：
  `app.py` 作为顶层模块加载，`solver` 也按顶层模块解析。
"""

from .app import (  # noqa: F401,E402
    CSV_HEADER,
    PRESETS,
    SNAPSHOT_DIGEST_FIELD,
    SNAPSHOT_FIELD,
    app,
    ticket_to_csv,
)
