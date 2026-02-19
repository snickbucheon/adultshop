from django.contrib import admin
from .models import Category, Product, ProductImage


class ProductImageInline(admin.TabularInline):
    model = ProductImage
    extra = 1


@admin.register(Category)
class CategoryAdmin(admin.ModelAdmin):
    search_fields = ("name",)


@admin.register(Product)
class ProductAdmin(admin.ModelAdmin):
    list_display = ("name", "category", "price_uzs", "stock", "is_active")
    list_filter = ("category", "is_active")
    search_fields = ("name",)
    list_editable = ("price_uzs", "stock", "is_active")
    inlines = [ProductImageInline]
