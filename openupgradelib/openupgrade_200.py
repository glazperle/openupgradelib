# Copyright 2026 Hunki Enterprises BV
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
import functools
import importlib
import json
import re
from pathlib import Path

from lxml import etree, html as lxml_html
from psycopg2 import sql

from odoo.tools.sql import SQL

from .openupgrade import logged_query, logger
from .openupgrade_tools import column_exists

try:
    from odoo.cli import upgrade_code

    spec = importlib.util.spec_from_file_location(
        "odoo_icon_upgrade_code",
        Path(upgrade_code.ROOT) / "upgrade_code" / "19.5-00-material-symbols-icons.py",
    )
    odoo_icon_upgrade_code = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(odoo_icon_upgrade_code)
except (ImportError, FileNotFoundError):
    logger.error(
        "Failed to import Odoo icon upgrade code. If there are views needing it, the "
        "migration will fail"
    )
    odoo_icon_upgrade_code = None


def migrate_qweb_fields(env, model_name, *field_names):
    """
    Migrate QWEB code in env[model_name].field_name for all field name in field_names:

    - change t-esc to t-out in attributes and inherited views
    - replace fontawesome classes with their material counterpart

    Call this function in an end-migration script to avoid unneccesary updates of
    records that are overwritten anyways during the migration
    """
    Model = env[model_name]
    fields = Model._fields
    columns = []
    conditions = []
    for field_name in field_names:
        columns.append(SQL.identifier(field_name))
        name = (
            SQL.identifier(field_name)
            if not fields[field_name].translate
            and not fields[field_name].company_dependent
            else SQL("%s::text", SQL.identifier(field_name))
        )
        conditions.append(SQL("%s LIKE '%%t-esc%%'", name))
        conditions.append(SQL("%s LIKE '%%fa-%%'", name))

    migrate_view_inheritance = False
    if model_name == "ir.ui.view":
        columns.append(SQL.identifier("inherit_id"))
        migrate_view_inheritance = True

    def migrate_scalar(field_name, val, migrate_view_inheritance):
        if new_val := migrate_qweb_string(val, migrate_view_inheritance):
            return SQL("%s=%s", SQL.identifier(field_name), new_val)

    def migrate_json(field_name, val, migrate_view_inheritance):
        new_val = {}
        for key, value in (val or {}).items():
            if new_value := migrate_qweb_string(value, migrate_view_inheritance):
                new_val[key] = new_value
        if new_val:
            fragment = SQL.identifier(field_name)
            for key, value in new_val.items():
                fragment = SQL(
                    "jsonb_set(%s, ARRAY [%s], %s)", fragment, key, json.dumps(value)
                )
            return SQL("%s=%s", SQL.identifier(field_name), fragment)

    migration_funcs = {
        field_name: migrate_scalar
        if not fields[field_name].company_dependent and not fields[field_name].translate
        else migrate_json
        for field_name in field_names
    }

    env.cr.execute(
        SQL(
            "SELECT id, %s FROM %s WHERE %s",
            SQL(", ").join(columns),
            SQL.identifier(Model._table),
            SQL(" OR ").join(conditions),
        )
    )
    if env.cr.rowcount:
        logger.info(
            "Migrating %s.%s for %d records",
            model_name,
            ",".join(field_names),
            env.cr.rowcount,
        )
    for record in env.cr.dictfetchall():
        updates = []
        for field_name in field_names:
            if update := migration_funcs[field_name](
                field_name,
                record[field_name],
                migrate_view_inheritance and bool(record["inherit_id"]),
            ):
                updates.append(update)
        if updates:
            env.cr.execute(
                SQL(
                    "UPDATE %s SET %s WHERE id=%s",
                    SQL.identifier(Model._table),
                    SQL(", ").join(updates),
                    record["id"],
                )
            )


RE_T_ESC_XPATH = re.compile(r"(?<![\w:-])t-esc(?![\w:-])")


def migrate_qweb_string(qweb_string, migrate_view_inheritance=False):
    """
    Migrate qweb code in qweb_string to v20.
    Return None if nothing has been changed.
    """
    if not qweb_string:
        return None
    changed = False

    try:
        tree, tree_to_string = _parse_qweb_string(qweb_string)
    except Exception:
        qweb_string = str(qweb_string)
        logger.exception(
            "failed to parse %.100s - not migrating qweb",
            qweb_string,
        )
        return None
    for element in tree.iter():
        if t_esc := element.get("t-esc"):
            element.set("t-out", element.get("t-out") or t_esc)
            del element.attrib["t-esc"]
            changed = True
        if css_class := element.get("class"):
            class_to_icon = odoo_icon_upgrade_code._class_to_icon(css_class)
            if class_to_icon:
                element.set("class", class_to_icon[0])
                element.set("data-icon", class_to_icon[1])
                changed = True
        # TODO: do the class transition for t-att*, in view interitance, ... ?
        if migrate_view_inheritance:
            if element.tag == "xpath":
                expr = element.get("expr", "")
                if "t-esc" in expr:
                    new_expr = RE_T_ESC_XPATH.sub("t-out", expr)
                    if new_expr != expr:
                        element.set("expr", new_expr)
                        changed = True
            elif element.tag == "attribute" and element.get("name") == "t-esc":
                element.set("name", "t-out")
                changed = True
    if not changed:
        return None
    return tree_to_string(tree)


def _parse_qweb_string(qweb_string):
    """
    Parse qweb_string as xml, xml fragment, html, html_fragment.
    Return tuple (tree, tree_to_string) where the first element is the root node of the
    parsed document, and the second a function to turn the tree back into a string
    Raise if qweb_string cannot be parsed
    """

    def remove_root(tree, tree_to_string):
        # remove <root>...</root>
        return tree_to_string(tree)[6:-7]

    tree_to_string = functools.partial(etree.tostring, encoding="unicode")
    try:
        tree = etree.fromstring(qweb_string)
    except etree.XMLSyntaxError:
        tree_to_string = functools.partial(remove_root, tree_to_string=tree_to_string)
        try:
            tree = etree.fromstring(f"<root>{qweb_string}</root>")
        except etree.XMLSyntaxError:
            tree_to_string = functools.partial(lxml_html.tostring, encoding="unicode")
            try:
                tree = lxml_html.fragment_fromstring(qweb_string)
            except etree.ParserError:
                tree_to_string = functools.partial(
                    remove_root, tree_to_string=tree_to_string
                )
                tree = lxml_html.fragment_fromstring(qweb_string, create_parent="root")
    return tree, tree_to_string


def fill_duration_tracking(env, model_name, table_name, field_name="stage_id"):
    """
    v20 stores mail.tracking.duration.mixin#duration_tracking, which was computed from
    the tracking values in v19. Without data, the v20 compute only starts counting at
    the migration. Fill it from the tracking history instead, in SQL, before the ORM
    creates the column:

    {"s": <current value id>, "d": <date the current value was set>,
    "<value id>": <minutes spent in that value before>, ...}

    Call this in the pre-migration of the module that defines the model.

    :param model_name: the name of the model using the mixin
    :param table_name: the table of the model
    :param field_name: the tracked many2one field (``_track_duration_field``)
    """
    cr = env.cr
    if not column_exists(cr, table_name, field_name):
        return
    if not column_exists(cr, table_name, "duration_tracking"):
        logged_query(
            cr,
            sql.SQL("ALTER TABLE {} ADD COLUMN duration_tracking JSONB").format(
                sql.Identifier(table_name)
            ),
        )
    cr.execute(
        "SELECT id FROM ir_model_fields WHERE model=%s AND name=%s",
        (model_name, field_name),
    )
    row = cr.fetchone()
    logged_query(
        cr,
        sql.SQL(
            """
            WITH tracking AS (
                SELECT
                    mail_message.res_id,
                    mail_tracking_value.id,
                    mail_tracking_value.create_date,
                    COALESCE(mail_tracking_value.old_value_integer, 0) AS value_id
                FROM mail_tracking_value
                JOIN mail_message
                    ON mail_message.id=mail_tracking_value.mail_message_id
                WHERE mail_tracking_value.field_id=%(field_id)s
                AND mail_message.model=%(model)s
            ),
            segment AS (
                SELECT
                    tracking.res_id,
                    tracking.value_id,
                    EXTRACT(EPOCH FROM tracking.create_date - COALESCE(
                        lag(tracking.create_date) OVER (
                            PARTITION BY tracking.res_id ORDER BY tracking.id
                        ),
                        record.create_date,
                        tracking.create_date
                    )) AS seconds
                FROM tracking
                JOIN {table} record ON record.id=tracking.res_id
            ),
            durations AS (
                SELECT res_id, jsonb_object_agg(value_id::text, minutes) AS minutes
                FROM (
                    SELECT res_id, value_id,
                        GREATEST(floor(sum(seconds) / 60), 0)::int AS minutes
                    FROM segment
                    GROUP BY res_id, value_id
                ) per_value
                GROUP BY res_id
            ),
            last_change AS (
                SELECT DISTINCT ON (res_id) res_id, create_date
                FROM tracking
                ORDER BY res_id, id DESC
            )
            UPDATE {table} record
            SET duration_tracking=COALESCE(durations.minutes, '{{}}'::jsonb)
                || jsonb_build_object(
                    's', COALESCE(record.{field}, 0),
                    'd', to_char(
                        COALESCE(last_change.create_date, record.create_date, now()),
                        'YYYY-MM-DD HH24:MI:SS'
                    )
                )
            FROM {table} source
            LEFT JOIN durations ON durations.res_id=source.id
            LEFT JOIN last_change ON last_change.res_id=source.id
            WHERE source.id=record.id AND record.duration_tracking IS NULL
            """
        ).format(table=sql.Identifier(table_name), field=sql.Identifier(field_name)),
        {"field_id": row[0] if row else 0, "model": model_name},
    )
