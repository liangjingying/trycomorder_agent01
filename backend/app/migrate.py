import argparse

from alembic import command

from app.migration import assert_database_current, head_revision, migration_config, upgrade_database


def main() -> None:
    parser = argparse.ArgumentParser(description="管理业务数据库的 Alembic 迁移")
    subparsers = parser.add_subparsers(dest="action", required=True)
    subparsers.add_parser("upgrade", help="升级到最新版本")
    subparsers.add_parser("current", help="显示当前版本")
    subparsers.add_parser("check", help="检查当前版本是否为最新")
    args = parser.parse_args()

    if args.action == "upgrade":
        upgrade_database()
    elif args.action == "current":
        command.current(migration_config())
    else:
        assert_database_current()
        print(f"Database schema is current: {head_revision()}")


if __name__ == "__main__":
    main()
