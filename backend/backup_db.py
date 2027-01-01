"""中文命令行：python backup_db.py backup|verify|restore ..."""
import argparse
import json
import os
from pathlib import Path
from db_maintenance import backup_database, restore_database, verify_database

BASE = Path(__file__).resolve().parent.parent
DEFAULT_DB = Path(os.getenv("XUANJIE_CONTENT_DB", str(BASE / "data" / "content_archive.sqlite3")))

parser = argparse.ArgumentParser(description="星海玄界资料库备份与恢复工具")
sub = parser.add_subparsers(dest="command", required=True)
sub.add_parser("verify", help="检查当前资料库完整性")
b = sub.add_parser("backup", help="创建资料库备份"); b.add_argument("destination", help="备份文件路径")
r = sub.add_parser("restore", help="从备份恢复资料库（必须先停止 Docker Compose 服务）"); r.add_argument("backup", help="备份文件路径")
args = parser.parse_args()
if args.command == "verify":
    result = verify_database(DEFAULT_DB)
elif args.command == "backup":
    result = backup_database(DEFAULT_DB, args.destination)
else:
    result = restore_database(args.backup, DEFAULT_DB)
print(json.dumps(result, ensure_ascii=False, indent=2))
if not result.get("valid", result.get("created", result.get("restored", False))):
    raise SystemExit(1)
