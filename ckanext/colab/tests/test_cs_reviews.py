"""Review routing must retain scoped permissions, CSRF and private responses."""
from types import SimpleNamespace

import pytest
from flask import Flask, g, url_for, redirect
from werkzeug.exceptions import BadRequest
import ckan.plugins.toolkit as tk
from ckanext.colab import cs_reviews as reviews


@pytest.fixture
def inbox(monkeypatch):
    app = Flask(__name__)
    app.secret_key = 'test-only'
    app.register_blueprint(reviews.blueprint)
    from ckanext.colab.controller import MyLogic
    app.add_url_rule('/colab/admin', 'colab.show_admin', MyLogic.show_admin)
    actor = SimpleNamespace(name='project-reviewer', sysadmin=False)
    allowed = {'managers': False, 'projects': False, 'joins': True, 'manager_joins': False}
    calls = []
    @app.before_request
    def identity():
        g.user = actor.name
        g.userobj = actor
    monkeypatch.setattr(reviews, 'can_review', lambda: bool(actor.name))
    monkeypatch.setattr(reviews, 'capabilities', lambda: allowed)
    monkeypatch.setattr(tk, '_', lambda value: value)
    monkeypatch.setattr(tk, 'url_for', url_for)
    monkeypatch.setattr(tk, 'redirect_to', redirect)
    monkeypatch.setattr(tk, 'render', lambda name, extra_vars: {'template': name, 'data': extra_vars})
    monkeypatch.setattr(tk, 'h', SimpleNamespace(flash_success=lambda value: None,
        flash_error=lambda value: None, flash_notice=lambda value: None))
    def action(name):
        def run(ctx, data):
            calls.append((name, ctx.get('user'), data))
            if name == 'csunesco_pathway_requests':
                return [{'id':'pending-pm','requested_role':'project_manager','status':'pending','review_state':'waiting_for_account_approval'}]
            if name == 'csunesco_admin_pending_list':
                return {'join_requests': [{'project_id':'own-project'}], 'project_requests': [],
                        'counts': {'join_requests':1,'project_requests':0}}
            return {'count':0,'results':[]}
        return run
    monkeypatch.setattr(tk, 'get_action', action)
    app.extensions['csrf'] = SimpleNamespace(protect=lambda: None)
    return app, actor, allowed, calls


def test_project_manager_reaches_only_the_scoped_join_queue(inbox):
    app, _, _, calls = inbox
    client = app.test_client()
    response = client.get('/colab/admin?tab=joins')
    assert response.status_code == 200
    assert response.headers['Cache-Control'] == 'private, no-store'
    assert response.json['data']['join_requests'] == [{'project_id':'own-project'}]
    assert calls[0][1] == 'project-reviewer'
    assert client.get('/colab/admin?tab=managers').status_code == 403
    assert client.get('/colab/admin?tab=projects').status_code == 403
    assert len(calls) == 1


def test_manager_filters_reach_canonical_action_without_copying_records(inbox):
    app, _, allowed, calls = inbox
    allowed['managers'] = True
    response = app.test_client().get('/colab/admin?tab=managers&status=rejected&q=River&offset=20')
    assert response.status_code == 200
    assert calls[-1] == ('csunesco_manager_list', 'project-reviewer',
                        {'status':'rejected','q':'River','offset':20,'limit':20})


def test_decision_is_post_only_and_csrf_precedes_domain_action(inbox):
    app, _, _, calls = inbox
    url = '/colab/admin/citizen-science/joins/p/u/approve'
    client = app.test_client()
    assert client.get(url).status_code == 405
    def reject_csrf():
        raise BadRequest('Missing CSRF token')
    app.extensions['csrf'].protect = reject_csrf
    assert client.post(url).status_code == 400
    assert not calls
    app.extensions['csrf'].protect = lambda: None
    response = client.post(url, data={'actor_username':'forged-admin'})
    assert response.status_code == 302
    assert response.location.endswith('/colab/admin?tab=joins')
    assert calls == [('csunesco_join_approve','project-reviewer',{'project_id':'p','user_id':'u'})]


def test_domain_permission_failure_cannot_be_overridden_by_colab(inbox, monkeypatch):
    app, _, _, _ = inbox
    def denied(*args):
        raise tk.NotAuthorized('Another project')
    monkeypatch.setattr(tk, 'get_action', lambda name: denied)
    response = app.test_client().post('/colab/admin/citizen-science/joins/other/u/approve')
    assert response.status_code == 403


def test_pm_project_queue_is_admin_only_and_keeps_waiting_state(inbox):
    app, actor, allowed, calls = inbox
    client=app.test_client()
    assert client.get('/colab/admin?tab=manager_joins').status_code==403
    allowed['manager_joins']=True
    response=client.get('/colab/admin?tab=manager_joins')
    assert response.status_code==200
    assert response.json['data']['manager_joins'][0]['review_state']=='waiting_for_account_approval'
    assert response.json['data']['count']==1


def test_join_rejection_needs_a_reason_and_passes_it_to_the_portal(inbox, monkeypatch):
    app, _, _, calls = inbox
    errors = []
    monkeypatch.setattr(tk, 'h', SimpleNamespace(flash_success=lambda value: None,
        flash_error=errors.append, flash_notice=lambda value: None))
    client = app.test_client()
    url = '/colab/admin/citizen-science/joins/p/u/reject'
    for reason in ('', '   ', 'too short'):
        response = client.post(url, data={'reason': reason})
        assert response.status_code == 302
        assert response.location.endswith('/colab/admin?tab=joins')
    assert calls == [] and len(errors) == 3
    response = client.post(url, data={'reason': '  The project is full this season.  '})
    assert response.status_code == 302
    assert calls == [('csunesco_join_reject', 'project-reviewer',
                      {'project_id': 'p', 'user_id': 'u', 'reason': 'The project is full this season.'})]


def test_bell_queue_is_scoped_and_reused_within_a_request(inbox, monkeypatch):
    app, actor, allowed, _ = inbox
    seen = []

    def counts(ctx, permissions):
        seen.append(ctx['user'])
        return {'joins': 2, 'projects': 7, 'managers': 3, 'manager_joins': 1}

    monkeypatch.setattr(reviews, '_pending_counts', counts)
    with app.test_request_context():
        g.user, g.userobj = actor.name, actor
        queue, = reviews.review_queues()
        assert queue['count'] == 2 and queue['url'] == '/colab/admin?tab=joins'
        assert reviews.pending_count() == 2
        assert seen == [actor.name]
    with app.test_request_context():
        g.user, g.userobj = actor.name, actor
        allowed['projects'] = True
        assert [q['tab'] for q in reviews.review_queues()] == ['joins', 'projects']
        assert len(seen) == 2
    with app.test_request_context():
        g.user, g.userobj = actor.name, actor
        allowed.update(managers=True, manager_joins=True)
        assert [q['tab'] for q in reviews.review_queues()] == list(reviews.TABS)
        assert reviews.pending_count() == 13


def test_bell_without_citizen_science_plugin(monkeypatch):
    def missing(name):
        raise KeyError(name)

    monkeypatch.setattr(tk, 'get_action', missing)
    with Flask(__name__).test_request_context():
        g.user = 'admin'
        g.userobj = SimpleNamespace(sysadmin=True)
        assert reviews.review_queues() == []
        assert reviews.pending_count() == 0


def test_admin_navigation_only_links_registered_routes(inbox):
    from pathlib import Path
    from ckanext.colab.plugin import ColabPlugin
    app, actor, allowed, _ = inbox
    actor.sysadmin = True
    allowed.update(managers=True, projects=True, manager_joins=True)
    site = Flask(__name__)
    for bp in ColabPlugin.get_blueprint(SimpleNamespace(name='colab', __module__=ColabPlugin.__module__)):
        site.register_blueprint(bp)
    admin = Path(reviews.__file__).parent / 'templates' / 'colab_temp'
    nav = site.jinja_env.from_string((admin / 'colab_cs' / 'nav.html').read_text())
    queues = [dict(tab=tab, count=1, label=tab, url='/colab/admin?tab=' + tab)
              for tab in reviews.TABS]
    with site.test_request_context():
        g.user, g.userobj = actor.name, actor
        html = nav.render(queues=queues, h=SimpleNamespace(url_for=url_for), c=g,
                          _=lambda message: message, tab='joins', capabilities=allowed)
        assert html.count('aria-current="page"') == 1
        assert all(row['url'] in html for row in queues)
        assert '/colab/admin/organizations' in html
        assert url_for('colab_cs.project_review', project_id='test') == (
            '/colab/admin/citizen-science/projects/test')


def test_separate_registration_count_does_not_double_count_cs(monkeypatch):
    import os
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from ckanext.colab.plugin import ColabPlugin
    from ckanext.colab.models.cool_plugin_table import CoolPluginTable, metadata

    engine = create_engine(os.environ.get('COLAB_TEST_DB', 'sqlite://'))
    if engine.dialect.name == 'sqlite':
        metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    try:
        monkeypatch.setattr(reviews.model, 'Session', session)
        session.add_all([CoolPluginTable(approved='Pending'),
                         CoolPluginTable(approved='Pending', rejected='rejected'),
                         CoolPluginTable(approved='approved')])
        monkeypatch.setattr(reviews, 'pending_count', lambda: 3)
        with Flask(__name__).test_request_context():
            helpers = ColabPlugin().get_helpers()
            g.userobj = SimpleNamespace(sysadmin=True)
            assert helpers['colab_non_cs_pending_count']() == 1
            assert helpers['colab_pending_count']() == 4
            g.userobj.sysadmin = False
            assert helpers['colab_non_cs_pending_count']() == 0
            assert helpers['colab_pending_count']() == 3
    finally:
        session.rollback()
        session.close()
        engine.dispose()
