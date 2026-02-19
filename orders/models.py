from django.db import models
from django.utils import timezone

from catalog.models import Product


class Customer(models.Model):
    tg_id = models.BigIntegerField(unique=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"tg:{self.tg_id}"


class Cart(models.Model):
    customer = models.OneToOneField(Customer, on_delete=models.CASCADE, related_name="cart")
    is_active = models.BooleanField(default=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"Cart({self.customer.tg_id})"


class CartItem(models.Model):
    cart = models.ForeignKey(Cart, on_delete=models.CASCADE, related_name="items")
    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name="cart_items")
    quantity = models.PositiveIntegerField(default=1)
    added_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ("cart", "product")

    def __str__(self):
        return f"{self.product.name} x{self.quantity}"

    @property
    def line_total(self) -> int:
        return self.product.price_uzs * self.quantity


# =========================
# ОФОРМЛЕНИЕ ЗАКАЗА
# =========================


class Order(models.Model):
    STATUS_NEW = "new"
    STATUS_WAITING_PAYMENT = "waiting_payment"
    STATUS_PAID = "paid"
    STATUS_CANCELED = "canceled"

    STATUS_CHOICES = [
        (STATUS_NEW, "Новый"),
        (STATUS_WAITING_PAYMENT, "Ожидает оплату"),
        (STATUS_PAID, "Оплачен"),
        (STATUS_CANCELED, "Отменён"),
    ]

    customer = models.ForeignKey(Customer, on_delete=models.PROTECT, related_name="orders")
    phone = models.CharField(max_length=32)
    total_uzs = models.PositiveBigIntegerField(default=0)

    status = models.CharField(max_length=32, choices=STATUS_CHOICES, default=STATUS_NEW)
    waiting_payment_at = models.DateTimeField(blank=True, null=True)
    paid_at = models.DateTimeField(blank=True, null=True)
    canceled_at = models.DateTimeField(blank=True, null=True)

    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"Order#{self.id} tg:{self.customer.tg_id} {self.total_uzs} UZS"


class OrderItem(models.Model):
    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name="items")
    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name="order_items")
    price_uzs = models.PositiveIntegerField()  # фиксируем цену на момент заказа
    quantity = models.PositiveIntegerField(default=1)

    def __str__(self):
        return f"{self.product.name} x{self.quantity}"

    @property
    def line_total(self) -> int:
        return self.price_uzs * self.quantity
