#!/bin/bash
# 仅首次初始化创建隔离集成测试库；未来案件库需单独授权，不复用法律库表。
set -euo pipefail
[[ "$MYSQL_TEST_DATABASE" =~ ^[a-zA-Z0-9_]+$ && "$MYSQL_USER" =~ ^[a-zA-Z0-9_]+$ ]]
grant_database="${MYSQL_TEST_DATABASE//_/\\_}"
MYSQL_PWD="$MYSQL_ROOT_PASSWORD" mysql --protocol=socket -u root <<SQL
CREATE DATABASE IF NOT EXISTS \`$MYSQL_TEST_DATABASE\` CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_as_cs;
GRANT ALL PRIVILEGES ON \`$grant_database\`.* TO '$MYSQL_USER'@'%';
SQL
