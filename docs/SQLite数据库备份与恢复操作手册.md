# 星海玄界 SQLite 数据库备份与恢复操作手册

适用版本：V0.2.23 及以上  
数据库：`data/content_archive.sqlite3`（资料、账户、会话和审计数据共用）

## 一、备份当前数据库

备份可在服务运行时执行。工具使用 Python SQLite Backup API 创建一致性快照，不直接复制正在写入的数据库文件。

Windows PowerShell：

```powershell
New-Item -ItemType Directory -Force data\backups | Out-Null
$stamp = Get-Date -Format "yyyyMMdd-HHmmss"
python backend\backup_db.py backup "data\backups\content-$stamp.sqlite3"
python backend\backup_db.py verify "data\backups\content-$stamp.sqlite3"
```

Linux/macOS：

```bash
mkdir -p data/backups
stamp=$(date -u +%Y%m%dT%H%M%SZ)
python backend/backup_db.py backup "data/backups/content-$stamp.sqlite3"
python backend/backup_db.py verify "data/backups/content-$stamp.sqlite3"
```

备份目标已存在时，工具拒绝覆盖，避免误删历史备份。验证会检查 SQLite integrity_check 和外键完整性。

## 二、从备份恢复

**恢复前必须停止所有正在使用该数据库的服务。** 不要在 backend 容器仍运行、或本机服务仍连接数据库时替换数据库文件。

PowerShell：

```powershell
docker compose down
python backend\backup_db.py restore "data\backups\content-备份时间.sqlite3"
python backend\backup_db.py verify
docker compose up -d --build
docker compose ps
```

Linux/macOS：

```bash
docker compose down
python backend/backup_db.py restore "data/backups/content-备份时间.sqlite3"
python backend/backup_db.py verify
docker compose up -d --build
docker compose ps
```

恢复流程会先校验备份，再创建当前数据库的恢复前安全副本（文件名包含 `.pre-restore-`），然后使用临时 SQLite 快照和原子替换完成恢复。恢复后会再次检查完整性与外键约束。若目标数据库不存在，则不创建恢复前副本。

## 三、重要注意事项

- `docker compose down` 不带 `-v`，不会删除项目的 bind-mounted `data/` 文件。
- 备份文件保存在 `data/backups/`，该目录已加入 Git 忽略规则，不会被提交到仓库。
- 不要把备份文件、恢复前安全副本或数据库文件上传到公开仓库。
- 建议将加密备份复制到独立磁盘或受控云存储；本目录不是异地备份。
- 当前工具不提供自动定时备份、加密、远程复制或自动保留清理策略。
- 本地 Windows 11 的实际备份恢复仍需在目标设备上执行；GitHub Actions 的容器演练不能替代本机验收。

## 四、验收证据

GitHub Actions Docker smoke job 执行在线备份、创建备份后的新增记录、停止 backend、从备份恢复、重新启动 backend，并验证：
1. 备份前已有记录恢复后仍存在且原文一致；
2. 备份后新增的记录在恢复后不存在；
3. 恢复后数据库完整性与外键检查通过；
4. 恢复前安全副本自动生成。
