from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("orders", "0002_order_models"),
    ]

    operations = [
        migrations.AddField(
            model_name="order",
            name="waiting_payment_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="order",
            name="paid_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="order",
            name="canceled_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AlterField(
            model_name="order",
            name="status",
            field=models.CharField(choices=[("new", "Новый"), ("waiting_payment", "Ожидает оплату"), ("paid", "Оплачен"), ("canceled", "Отменён")], default="new", max_length=32),
        ),
    ]
