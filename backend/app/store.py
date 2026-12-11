"""Durable module records; a write transaction holds its snapshot through validation."""

from contextlib import closing, contextmanager
from contextvars import ContextVar
import json
import os
from pathlib import Path
import sqlite3

from app.seed import SEED_ROWS


class Store:
    def __init__(self):
        self.path = Path(os.environ.get("WORKBENCH_DB", "runtime/workbench.sqlite3"))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.active = ContextVar("workbench_transaction", default=None)
        # 跨模块事务（edit_many）的模块快照，事务内 rows() 统一从这里读。
        self.snapshot = ContextVar("workbench_snapshot", default=None)
        with closing(self.connect()) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS modules (name TEXT PRIMARY KEY, records TEXT NOT NULL)"
            )
            db.executemany(
                "INSERT OR IGNORE INTO modules VALUES (?,?)",
                [
                    (name, json.dumps(rows, ensure_ascii=False))
                    for name, rows in SEED_ROWS.items()
                ],
            )
            # 旧库升级：新增模块在既有数据库里补齐空表，避免读不到模块。
            known = {name for (name,) in db.execute("SELECT name FROM modules")}
            db.executemany(
                "INSERT OR IGNORE INTO modules VALUES (?,?)",
                [
                    (name, json.dumps(rows, ensure_ascii=False))
                    for name, rows in SEED_ROWS.items()
                    if name not in known
                ],
            )

    def connect(self):
        return sqlite3.connect(self.path, timeout=10)

    @contextmanager
    def edit(self, module):
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            records = self.read(db, module)
            token = self.active.set((db, module, records))
            try:
                yield
                db.execute(
                    "UPDATE modules SET records=? WHERE name=?",
                    (json.dumps(records, ensure_ascii=False), module),
                )
            finally:
                self.active.reset(token)

    @contextmanager
    def edit_many(self, modules):
        """跨模块事务：一次写入多个模块，整笔提交或整笔回滚。

        事务内所有模块共享同一个数据库连接与快照；BEGIN IMMEDIATE 取得
        写锁，两个经办同时提交同一班组领工时只有一笔能进入临界区。
        """
        ordered = list(dict.fromkeys(modules))
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            snapshot = {name: self.read(db, name) for name in ordered}
            primary = ordered[0]
            token = self.active.set((db, primary, snapshot[primary]))
            snap_token = self.snapshot.set(snapshot)
            try:
                yield snapshot
                db.executemany(
                    "UPDATE modules SET records=? WHERE name=?",
                    [
                        (json.dumps(records, ensure_ascii=False), name)
                        for name, records in snapshot.items()
                    ],
                )
            finally:
                self.active.reset(token)
                self.snapshot.reset(snap_token)

    @staticmethod
    def read(db, module):
        row = db.execute(
            "SELECT records FROM modules WHERE name=?", (module,)
        ).fetchone()
        return json.loads(row[0]) if row else []

    def module_names(self):
        return sorted(SEED_ROWS)

    def rows(self, module):
        active = self.active.get()
        if active:
            db, current, records = active
            if module == current:
                return records
            # 跨模块事务（edit_many）：快照保存在 ContextVar，事务内读到同一份数据。
            snapshot = self.snapshot.get()
            if snapshot is not None and module in snapshot:
                return snapshot[module]
            return self.read(db, module)
        with closing(self.connect()) as db:
            return self.read(db, module)

    def find(self, module, entry_id):
        return next((row for row in self.rows(module) if row["id"] == entry_id), None)

    def overview(self):
        with closing(self.connect()) as db:
            modules = []
            for key, encoded in db.execute(
                "SELECT name, records FROM modules ORDER BY name"
            ):
                rows = json.loads(encoded)
                modules.append(
                    dict(
                        name=key,
                        created=len(rows),
                        pending=sum(bool(r.get("pending")) for r in rows),
                        abnormal=sum(bool(r.get("abnormal")) for r in rows),
                    )
                )
        cards = [{"label": "业务模块", "value": len(modules)}]
        for field, label in [
            ("created", "记录总数"),
            ("pending", "待处理"),
            ("abnormal", "异常量"),
        ]:
            cards.append({"label": label, "value": sum(row[field] for row in modules)})
        return {"cards": cards, "modules": modules}


store = Store()
