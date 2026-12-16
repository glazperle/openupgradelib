# Copyright 2026 Hunki Enterprises BV
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
import unittest

from . import common

# set in setUp
openupgrade_200 = None


class TestOpenupgradelibV20(common.TestOpenupgradelibCommon):
    def setUp(self):
        super().setUp()
        if common.openupgrade.version_info[0] != 20:
            raise unittest.SkipTest("Skipping v20-specific tests")
        global openupgrade_200
        openupgradelib = __import__("openupgradelib", fromlist=["openupgrade_200"])
        openupgrade_200 = openupgradelib.openupgrade_200

    def test_migrate_qweb_fields(self):
        """
        Test that qweb fields are converted correctly
        """
        view = self.env["ir.ui.view"].create(
            {
                "type": "qweb",
                "arch_db": """<div><span t-esc="object.value1"/>EN</div>""",
            }
        )
        view.update_field_translations("arch_db", {"fr_FR": {"EN": "FR"}})
        inherited_view = self.env["ir.ui.view"].create(
            {
                "type": "qweb",
                "inherit_id": view.id,
                "arch_db": """
                <data>
                <xpath expr="//span[@t-esc]" position="after">
                    <span t-out="object.value3" t-esc="object.value4" />
                    <span>Don't use t-esc any more</span>
                </xpath>
                <xpath expr="//span[@t-esc='object.value1']" position="attributes">
                    <attribute name="t-esc">object.value2</attribute>
                </xpath>
                </data>
            """,
            }
        )
        openupgrade_200.migrate_qweb_fields(
            self.env, "ir.ui.view", "arch_db", "arch_prev"
        )
        view.invalidate_model()
        self.assertEqual(view.arch_db, """<div><span t-out="object.value1"/>EN</div>""")
        self.assertEqual(
            view.with_context(lang="fr_FR").arch_db,
            """<div><span t-out="object.value1"/>FR</div>""",
        )
        self.assertEqual(
            view.arch_prev, """<div><span t-out="object.value1"/>EN</div>"""
        )
        self.assertEqual(
            inherited_view.arch_db,
            """<data>
                <xpath expr="//span[@t-out]" position="after">
                    <span t-out="object.value3"/>
                    <span>Don't use t-esc any more</span>
                </xpath>
                <xpath expr="//span[@t-out='object.value1']" position="attributes">
                    <attribute name="t-out">object.value2</attribute>
                </xpath>
                </data>""",
        )

    def test_migrate_qweb_string(self):
        """
        Test that migrate_qweb_string handles fragments correctly
        """
        migrate = openupgrade_200.migrate_qweb_string
        self.assertFalse(migrate("don't use <b>t-esc</b> any more!"))
        self.assertEqual(
            migrate('<div class="fa other-class fa-folder"/>'),
            '<div class="oi oi-filled other-class" data-icon="folder"/>',
        )
        self.assertEqual(
            migrate('some html <br> <t t-esc="test"/>'),
            'some html <br> <t t-out="test"></t>',
        )
        self.assertEqual(
            migrate('<div><br> <t t-esc="test"/></div>'),
            '<div><br> <t t-out="test"></t></div>',
        )
        with self.assertLogs("OpenUpgrade", "ERROR"):
            self.assertFalse(migrate(object()))

    def test_get_many2one_references(self):
        """
        Test that the model column of many2one references is never None, which
        merge_models and merge_records format into SQL identifiers
        """
        references = common.openupgrade.get_many2one_references(self.env.cr)
        self.assertTrue(references)
        self.assertFalse([ref for ref in references if None in ref])

    def test_add_columns_zero(self):
        """
        Test that add_columns fills numeric columns with an initial value of 0,
        and still leaves columns without initial value (None, False, '') empty
        """
        # schema changes: roll back, so that no lock stays for the next test
        self.addCleanup(self.env.cr.rollback)
        common.openupgrade.add_columns(
            self.env,
            [
                ("res.partner", "ou_test_zero_float", "float", 0.0, "res_partner"),
                ("res.partner", "ou_test_zero_int", "integer", 0, "res_partner"),
                ("res.partner", "ou_test_none", "integer", None, "res_partner"),
                # no initial value, as before
                ("res.partner", "ou_test_false", "integer", False, "res_partner"),
                ("res.partner", "ou_test_empty", "char", "", "res_partner"),
            ],
        )
        self.env.cr.execute(
            "SELECT count(*) FROM res_partner WHERE ou_test_zero_float IS NULL"
            " OR ou_test_zero_int IS NULL"
        )
        self.assertEqual(self.env.cr.fetchone()[0], 0)
        self.env.cr.execute(
            "SELECT count(*) FROM res_partner WHERE ou_test_none IS NOT NULL"
            " OR ou_test_false IS NOT NULL OR ou_test_empty IS NOT NULL"
        )
        self.assertEqual(self.env.cr.fetchone()[0], 0)

    def test_rename_fields_xmlid(self):
        """
        Test that rename_fields renames the xmlid of the field entry, so that no
        xmlid of the old field name stays behind
        """
        # schema changes: roll back, so that no lock stays for the next test
        self.addCleanup(self.env.cr.rollback)
        self.env.cr.execute("ALTER TABLE res_partner ADD COLUMN ou_test_old varchar")
        self.env.cr.execute(
            """
            INSERT INTO ir_model_fields (model_id, model, name, field_description,
                ttype, state, store)
            SELECT id, 'res.partner', 'ou_test_old', '{"en_US": "OU test"}',
                'char', 'base', TRUE
            FROM ir_model WHERE model = 'res.partner'
            RETURNING id
            """
        )
        field_id = self.env.cr.fetchone()[0]
        self.env.cr.execute(
            """
            INSERT INTO ir_model_data (module, name, model, res_id)
            VALUES ('base', 'field_res_partner__ou_test_old', 'ir.model.fields', %s)
            """,
            (field_id,),
        )
        common.openupgrade.rename_fields(
            self.env, [("res.partner", "res_partner", "ou_test_old", "ou_test_new")]
        )
        self.env.cr.execute(
            "SELECT name FROM ir_model_data WHERE model = 'ir.model.fields'"
            " AND res_id = %s",
            (field_id,),
        )
        self.assertEqual(
            [row[0] for row in self.env.cr.fetchall()],
            ["field_res_partner__ou_test_new"],
        )

    def test_fill_duration_tracking(self):
        """
        Test that fill_duration_tracking computes the minutes spent in each value of
        the tracked field from the tracking history, and the current value with the
        date it was set
        """
        # schema changes: roll back, so that no lock stays for the next test
        self.addCleanup(self.env.cr.rollback)
        if "mail.tracking.value" not in self.env:
            raise unittest.SkipTest("mail is not installed")
        cr = self.env.cr
        cr.execute(
            "CREATE TABLE ou_test_tracked (id serial PRIMARY KEY, stage_id int,"
            " create_date timestamp)"
        )
        cr.execute(
            "INSERT INTO ou_test_tracked (stage_id, create_date)"
            " VALUES (2, '2026-01-01 00:00:00') RETURNING id"
        )
        record_id = cr.fetchone()[0]
        field = self.env["ir.model.fields"].search([], limit=1)
        cr.execute(
            """
            INSERT INTO mail_message (model, res_id, message_type, date)
            VALUES ('ou.test.tracked', %s, 'notification', '2026-01-01 01:00:00')
            RETURNING id
            """,
            (record_id,),
        )
        message_id = cr.fetchone()[0]
        cr.execute(
            """
            INSERT INTO mail_tracking_value (mail_message_id, field_id,
                old_value_integer, new_value_integer, create_date)
            VALUES (%s, %s, 1, 2, '2026-01-01 01:00:00')
            """,
            (message_id, field.id),
        )
        cr.execute(
            "UPDATE ir_model_fields SET model='ou.test.tracked', name='stage_id'"
            " WHERE id = %s",
            (field.id,),
        )
        openupgrade_200.fill_duration_tracking(
            self.env, "ou.test.tracked", "ou_test_tracked"
        )
        cr.execute(
            "SELECT duration_tracking FROM ou_test_tracked WHERE id = %s", (record_id,)
        )
        self.assertEqual(
            cr.fetchone()[0], {"1": 60, "s": 2, "d": "2026-01-01 01:00:00"}
        )
