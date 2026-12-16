"""Project tasks are not sent to SAP after all (they need a labor resource and
'Service fulfillment via project', which the web service cannot set): removed."""
from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("api", "0012_sap_project_tasks")]

    operations = [
        migrations.RemoveField(model_name="sapclientconfig", name="project_tasks"),
        migrations.DeleteModel(name="SapProjectTask"),
    ]
