from django.apps import AppConfig


def _plain_bulk_insert():
    """
    Django 5.2 inserts several rows on Postgres with UNNEST(%s::varchar[], ...).
    Our original tables use Postgres enum types (e.g. line_currency), and
    Postgres will not put varchar into an enum column without a cast, so every
    multi-row insert into such a table failed ("column currency is of type
    line_currency but expression is of type character varying").
    Going back to the plain VALUES (...), (...) insert lets Postgres convert the
    text itself, as it always did.
    """
    try:
        from django.db.backends.postgresql import compiler as pg
        from django.db.models.sql.compiler import SQLInsertCompiler as Base
    except ImportError:  # older Django: no UNNEST insert
        return
    if getattr(pg, "SQLInsertCompiler", None) is not None and pg.SQLInsertCompiler is not Base:
        pg.SQLInsertCompiler.assemble_as_sql = Base.assemble_as_sql


class ApiConfig(AppConfig):
    name = "api"
    default_auto_field = "django.db.models.AutoField"

    def ready(self):
        _plain_bulk_insert()
        from api.lib import scheduler

        scheduler.maybe_start()  # daily digest + weekly statements (only on the live server)
