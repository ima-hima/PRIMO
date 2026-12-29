from django.conf import settings
from django.contrib import admin
from django.urls import include, path

from web import views

admin.site.site_header = "PRIMO Adminstration"
admin.site.site_title = "PRIMO"
# Next default: "Django site admin"
# admin.site.index_title = 'Features area'
# Next default: "Django site admin"
# admin.site.site_title = 'HTML title from administration'

urlpatterns = [
    path("", views.IndexView.as_view(), name="index"),
    path("admin/backup/", views.backup_table, name="backup_table"),
    path("admin/upload/", views.upload_csv, name="upload_csv"),
    path("admin/upload/skull/", views.upload_skull_csv, name="upload_skull_csv"),
    path(
        "admin/upload/specimen/", views.upload_specimen_csv, name="upload_specimen_csv"
    ),
    path(
        "admin/upload/locality/", views.upload_locality_csv, name="upload_locality_csv"
    ),
    path("admin/upload/country/", views.upload_country_csv, name="upload_country_csv"),
    path(
        "admin/upload/institute/",
        views.upload_institute_csv,
        name="upload_institute_csv",
    ),
    path(
        "admin/upload/observer/",
        views.upload_observer_csv,
        name="upload_observer_csv",
    ),
    path("admin/upload/taxon/", views.upload_taxon_csv, name="upload_taxon_csv"),
    path(
        "admin/upload/variable/",
        views.upload_variable_csv,
        name="upload_variable_csv",
    ),
    path(
        "admin/upload/status/<str:job_id>/", views.upload_status, name="upload_status"
    ),
    path("admin/restore/", views.restore_table, name="restore_table"),
    path("admin/delete-backup/", views.delete_backup, name="delete_backup"),
    path("admin/", admin.site.urls, name="admin"),
    path("email/", views.email, name="email"),
    path("entity_relation_diagram/", views.entity_relation_diagram, name="erd"),
    path("login/", views.log_in, name="login"),
    path("accounts/login/", views.log_in, name="login"),
    path("logout/", views.logout_view, name="logout"),
    path("download_success/", views.download_success, name="download_success"),
    path("export/<str:scalar_or_3d>/", views.export, name="export"),
    path(
        "export/<str:scalar_or_3d>/<str:which_3d_output_type>",
        views.export,
        name="export",
    ),
    path(
        "parameter_selection/<str:current_table>",
        views.parameter_selection,
        name="parameter_selection",
    ),
    path("preview", views.preview, name="preview"),
    path(
        "initialize_query/<str:scalar_or_3d>",
        views.initialize_query,
        name="initialize_query",
    ),
    # If there's no GET, it defaults to scalar.
    path("initialize_query/", views.initialize_query, name="initialize_query"),
    path("query_start/", views.query_start, name="query_start"),
    path("change_password/", views.change_password, name="change_password"),
]

if settings.DEBUG:
    import debug_toolbar

    urlpatterns = [
        path("__debug__/", include(debug_toolbar.urls)),
    ] + urlpatterns
