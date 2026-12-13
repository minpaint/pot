from django.urls import path
from . import views

app_name = 'gpd'

urlpatterns = [
    path('', views.index, name='index'),
    path('new/', views.contract_edit, name='create'),
    path('contractor/save/', views.contractor_save, name='contractor_save'),
    path('<int:pk>/', views.detail, name='detail'),
    path('<int:pk>/edit/', views.contract_edit, name='edit'),
    path('<int:pk>/document/', views.contract_document, name='document'),
    path('<int:pk>/act/new/', views.act_create, name='act_create'),
    path('<int:pk>/act/<int:act_pk>/edit/', views.act_create, name='act_edit'),
    path('act/<int:pk>/document/', views.act_document, name='act_document'),
    path('contractors/', views.contractors, name='contractors'),
    path('contractors/<int:pk>/medical/', views.contractor_medical, name='contractor_medical'),
    path('<int:pk>/documents/', views.contract_documents, name='documents'),
    path('settings/', views.settings_view, name='settings'),
    path('settings/template/new/', views.template_edit, name='template_create'),
    path('settings/template/<int:pk>/', views.template_edit, name='template_edit'),
    path('settings/template/<int:pk>/file/', views.template_file, name='template_file'),
]
