import copy

from django.db import migrations
from django.db.models import F
from django.utils import timezone


def repair_course_discussion_message_columns(apps, schema_editor):
    CourseDiscussionMessage = apps.get_model('lms', 'CourseDiscussionMessage')
    database = schema_editor.connection.alias
    table_name = CourseDiscussionMessage._meta.db_table
    with schema_editor.connection.cursor() as cursor:
        existing_columns = {
            column.name
            for column in schema_editor.connection.introspection.get_table_description(
                cursor,
                table_name,
            )
        }

    if 'is_deleted' not in existing_columns:
        schema_editor.add_field(
            CourseDiscussionMessage,
            CourseDiscussionMessage._meta.get_field('is_deleted'),
        )

    if 'updated_at' not in existing_columns:
        updated_at_field = copy.copy(
            CourseDiscussionMessage._meta.get_field('updated_at'),
        )
        updated_at_field.default = timezone.now
        schema_editor.add_field(CourseDiscussionMessage, updated_at_field)
        CourseDiscussionMessage.objects.using(database).update(
            updated_at=F('created_at'),
        )


class Migration(migrations.Migration):

    dependencies = [
        ('lms', '0006_coursediscussionthread_coursediscussionmessage_and_more'),
    ]

    operations = [
        migrations.RunPython(
            repair_course_discussion_message_columns,
            migrations.RunPython.noop,
        ),
    ]
