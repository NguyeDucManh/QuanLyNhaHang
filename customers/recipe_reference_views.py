from django.core.paginator import Paginator
from django.db import connection
from django.shortcuts import render,get_object_or_404
from django.views.decorators.http import require_GET
from .rbac import role_required,capability_required
from .recipe_reference_models import RecipeReference


@role_required('ADMIN','MANAGER')
@capability_required('customers.view_recipeingredient')
@require_GET
def recipe_references(request,pk=None):
    if RecipeReference._meta.db_table not in connection.introspection.table_names():
        return render(request,'admin/recipe_references.html',{'admin_page':'recipes','schema_missing':True},status=503)
    rows=RecipeReference.objects.all();query=request.GET.get('q','').strip()[:160];category=request.GET.get('category','').strip()[:40]
    if query:rows=rows.filter(name__icontains=query)
    if category:rows=rows.filter(category=category)
    selected=get_object_or_404(RecipeReference,pk=pk) if pk is not None else None
    response=render(request,'admin/recipe_references.html',{'admin_page':'recipes','total':RecipeReference.objects.count(),'pagination':Paginator(rows,25).get_page(request.GET.get('page')),'selected':selected,'query':query,'selected_category':category,'categories':RecipeReference.objects.order_by('category').values_list('category',flat=True).distinct()})
    response['Cache-Control']='no-store, private';return response
