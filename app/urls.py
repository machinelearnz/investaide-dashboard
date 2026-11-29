# -*- encoding: utf-8 -*-
"""
Copyright (c) 2019 - present AppSeed.us
"""

from django.urls import path, re_path
from app import views
from app import ia_captain_quirk_api

urlpatterns = [

    # Captain Quirk Stateless REST API Endpoints
    path('api/captain-quirk/analyze/', ia_captain_quirk_api.captain_quirk_analyze, name='captain_quirk_analyze'),
    path('api/captain-quirk/chat/', ia_captain_quirk_api.captain_quirk_chat, name='captain_quirk_chat'),

    # The home page
    path('', views.index, name='home'),
    path('api/ticker-search/', views.ticker_search, name='ticker_search'),
    path('api/ai-analysis-json/', views.export_ai_analysis_json, name='ai_analysis_json'),
    path('coffee-can.html', views.ccan, name='coffee'),
    path('co_fins.html', views.cofin, name='cofin'),

    # Matches any html file
    re_path(r'^.*\.*', views.pages, name='pages'),

]
