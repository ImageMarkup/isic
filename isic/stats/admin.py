from django.contrib import admin

from isic.core.admin import StaffReadonlyAdmin
from isic.stats.models import GaMetrics


@admin.register(GaMetrics)
class GaMetricsAdmin(StaffReadonlyAdmin):
    list_display = ["range_start", "range_end", "num_sessions"]
    ordering = ["-range_start"]
