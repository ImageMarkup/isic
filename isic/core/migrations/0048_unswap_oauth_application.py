from django.db import migrations

# IsicOAuthApplication only existed to allow regex redirect URIs, which django-oauth-toolkit's
# hostname wildcards replaced. Un-swapping moves the swapped table into the stock model's place
# so the existing applications, their client IDs and their tokens survive, and leaves the data in
# the table every later django-oauth-toolkit migration expects.
#
# Production still has a stock table from before the model was swapped in 2022. Nothing refers
# to it, its rows were recreated in the swapped table back then, and it was never migrated past
# that point, so it's dropped (irreversibly) to make room. A fresh database also has a stock
# table, created empty by django-oauth-toolkit's own migrations now that nothing swaps it out.

STOCK_TABLE = "oauth2_provider_application"
SWAPPED_TABLE = "core_isicoauthapplication"
REFERENCING_TABLES = [
    "oauth2_provider_accesstoken",
    "oauth2_provider_grant",
    "oauth2_provider_idtoken",
    "oauth2_provider_refreshtoken",
]


def _table_exists(schema_editor, table):
    with schema_editor.connection.cursor() as cursor:
        return table in schema_editor.connection.introspection.table_names(cursor)


def _application_fk_constraints(schema_editor, table):
    with schema_editor.connection.cursor() as cursor:
        constraints = schema_editor.connection.introspection.get_constraints(cursor, table)
    return [
        name
        for name, details in constraints.items()
        if details["foreign_key"] and details["columns"] == ["application_id"]
    ]


def _rename_content_type(apps):
    ContentType = apps.get_model("contenttypes", "ContentType")
    Permission = apps.get_model("auth", "Permission")
    # A content type for the model's new identity can only be a leftover, such as production's
    # from before the swap. Its permissions go with it, and admin log entries lose their link.
    ContentType.objects.filter(app_label="oauth2_provider", model="application").delete()
    ContentType.objects.filter(app_label="core", model="isicoauthapplication").update(
        app_label="oauth2_provider", model="application"
    )
    for permission in Permission.objects.filter(
        content_type__app_label="oauth2_provider",
        content_type__model="application",
        codename__endswith="_isicoauthapplication",
    ):
        permission.codename = permission.codename.replace("_isicoauthapplication", "_application")
        permission.save(update_fields=["codename"])


def forwards(apps, schema_editor):
    quote = schema_editor.quote_name
    for table in REFERENCING_TABLES:
        for constraint in _application_fk_constraints(schema_editor, table):
            schema_editor.execute(f"ALTER TABLE {quote(table)} DROP CONSTRAINT {quote(constraint)}")
    if _table_exists(schema_editor, STOCK_TABLE):
        stock_rows = apps.get_model("oauth2_provider", "Application")._default_manager.count()
        swapped_rows = apps.get_model("core", "IsicOAuthApplication")._default_manager.count()
        if stock_rows and not swapped_rows:
            raise RuntimeError(
                f"{STOCK_TABLE} holds the applications but {SWAPPED_TABLE} is empty; this database"
                " doesn't look like it had the swapped model in use."
            )
        schema_editor.execute(f"DROP TABLE {quote(STOCK_TABLE)}")
    schema_editor.execute(f"ALTER TABLE {quote(SWAPPED_TABLE)} RENAME TO {quote(STOCK_TABLE)}")
    for table in REFERENCING_TABLES:
        schema_editor.execute(
            f"ALTER TABLE {quote(table)} "
            f"ADD CONSTRAINT {quote(f'{table}_application_id_fk')} "
            f"FOREIGN KEY (application_id) REFERENCES {quote(STOCK_TABLE)} (id) "
            "DEFERRABLE INITIALLY DEFERRED"
        )
    _rename_content_type(apps)


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0047_isicoauthapplication_oauth_toolkit_3"),
        ("oauth2_provider", "0022_refreshtoken_token_family_index"),
        ("contenttypes", "0002_remove_content_type_name"),
        ("auth", "0012_alter_user_first_name_max_length"),
        ("admin", "0003_logentry_add_action_flag_choices"),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            state_operations=[migrations.DeleteModel(name="IsicOAuthApplication")],
            database_operations=[migrations.RunPython(forwards, elidable=False)],
        ),
    ]
