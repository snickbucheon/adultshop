from django.contrib import admin
from .models import Customer, Cart, CartItem, Order, OrderItem


class CartItemInline(admin.TabularInline):
    model = CartItem
    extra = 0


@admin.register(Customer)
class CustomerAdmin(admin.ModelAdmin):
    list_display = ("tg_id", "created_at")
    search_fields = ("tg_id",)


@admin.register(Cart)
class CartAdmin(admin.ModelAdmin):
    list_display = ("customer", "is_active", "updated_at")
    inlines = [CartItemInline]


class OrderItemInline(admin.TabularInline):
    model = OrderItem
    extra = 0


@admin.register(Order)
class OrderAdmin(admin.ModelAdmin):
    list_display = ("id", "customer", "phone", "total_uzs", "status", "waiting_payment_at", "paid_at", "canceled_at", "created_at")
    list_filter = ("status", "created_at", "waiting_payment_at")
    search_fields = ("id", "customer__tg_id", "phone")
    inlines = [OrderItemInline]
