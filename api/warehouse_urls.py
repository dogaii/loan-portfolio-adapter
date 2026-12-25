from django.urls import path

from .warehouse_views import DataView, ProfileView, RunView, SyncView

urlpatterns = [
    path("sync", SyncView.as_view(), name="warehouse-sync"),
    path("data", DataView.as_view(), name="warehouse-data"),
    path("profiling", ProfileView.as_view(), name="warehouse-profiling"),
    path("sync-runs", RunView.as_view(), name="warehouse-runs"),
]
