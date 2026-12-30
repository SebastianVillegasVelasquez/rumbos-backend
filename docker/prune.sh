#!/bin/sh
# Leaves in the builder only what the running app needs. A name that no longer
# exists is an error, so that an update of a package is noticed here.
set -eu

packages=/app/.venv/lib/python3.13/site-packages
python=/usr/local/lib/python3.13

cd "$packages"
# Uploaded fonts are only read (ttLib); these parts of fontTools make or edit them.
for part in cu2qu designspaceLib merge mtiLib qu2cu subset svgLib ufoLib varLib voltLib; do
  rm -r "fontTools/$part"
done
# The database is always PostgreSQL.
for dialect in mssql mysql oracle sqlite; do
  rm -r "sqlalchemy/dialects/$dialect"
done
rm -r sqlalchemy/testing alembic/testing asyncpg/_testbase

find . -type f \( -name '*.c' -o -name '*.cpp' -o -name '*.h' -o -name '*.pyi' \
  -o -name '*.pyx' -o -name '*.pxd' -o -name '*.pxi' \) -delete
# Debug symbols. The libraries in *.libs were rewritten by the wheel's builder
# and do not survive this.
find . -name '*.so' -not -path '*.libs/*' -exec strip --strip-unneeded {} +

cd "$python"
rm -r ensurepip idlelib pydoc_data tkinter turtledemo turtle.py site-packages/pip* config-*
# Interactive use, SQLite and Python's own tests, with the libraries they bring.
rm -r sqlite3 curses lib-dynload/_sqlite3.* lib-dynload/_curses* lib-dynload/readline.* \
  lib-dynload/_tkinter.* lib-dynload/_gdbm.* lib-dynload/_dbm.* lib-dynload/_test* lib-dynload/_ctypes_test.*
cd /usr/local
rm -r include share lib/pkgconfig
rm -f bin/idle* bin/pip* bin/pydoc* bin/*-config
find /usr/local -name '*.so*' -type f -exec strip --strip-unneeded {} +
