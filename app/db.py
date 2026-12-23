import json
import sqlite3
import threading
import time
import uuid

from .config import DATA

_lock = threading.RLock()
_con = sqlite3.connect(DATA / "app.db", check_same_thread=False, isolation_level=None)
_con.row_factory = sqlite3.Row
_con.execute("pragma journal_mode=wal")
_con.execute("pragma foreign_keys=on")
_con.executescript("""
create table if not exists jobs(
  id text primary key, url text not null, video_id text not null, quality text not null,
  title text, channel text, duration real, file text, created_at real not null);
create table if not exists tasks(
  id integer primary key, job_id text not null references jobs(id) on delete cascade,
  kind text not null, status text not null, stage text default '', detail text default '',
  frac real default 0, error text default '', retry_at real, created_at real not null,
  finished_at real, unique(job_id, kind));
create table if not exists steps(
  job_id text not null references jobs(id) on delete cascade, key text not null,
  value text not null, primary key(job_id, key));
""")


def q(sql, *args):
    with _lock:
        return [dict(r) for r in _con.execute(sql, args).fetchall()]


def one(sql, *args):
    rows = q(sql, *args)
    return rows[0] if rows else None


def add_job(url, video_id, quality):
    job_id = uuid.uuid4().hex[:10]
    q("insert into jobs(id,url,video_id,quality,created_at) values(?,?,?,?,?)",
      job_id, url, video_id, quality, time.time())
    add_task(job_id, "report")
    return job_id


def add_task(job_id, kind):
    q("insert into tasks(job_id,kind,status,created_at) values(?,?,'queued',?) "
      "on conflict(job_id,kind) do update set status='queued', error='', retry_at=null, created_at=excluded.created_at",
      job_id, kind, time.time())


def update(table, row_id, **fields):
    sets = ",".join(f"{k}=?" for k in fields)
    q(f"update {table} set {sets} where id=?", *fields.values(), row_id)


def get_step(job_id, key):
    row = one("select value from steps where job_id=? and key=?", job_id, key)
    return json.loads(row["value"]) if row else None


def put_step(job_id, key, value):
    # "where exists" makes a late write after a delete harmless
    q("insert or replace into steps select ?,?,? where exists(select 1 from jobs where id=?)",
      job_id, key, json.dumps(value, ensure_ascii=False), job_id)


def steps(job_id, prefix=""):
    rows = q("select key,value from steps where job_id=? and substr(key,1,?)=? order by key",
             job_id, len(prefix), prefix)
    return {r["key"]: json.loads(r["value"]) for r in rows}
