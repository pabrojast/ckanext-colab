"""Read a signed-in user's own Colab details for the Citizen Science profile."""
import sqlalchemy as sa
import ckan.model as model


def registration_details(user):
    # Legacy registrations have no CKAN user ID. A name or email alone
    # would also match accounts that no longer belong to the applicant.
    if not user or not user.name or not (user.email or '').strip():
        return {}
    inspector = sa.inspect(model.Session.get_bind())
    if not inspector.has_table('colab'):
        return {}
    # Only the newer schema stores a birth date and supports soft deletion.
    # The older age field is insufficient to infer an exact date of birth.
    columns = {item['name'] for item in inspector.get_columns('colab')}
    fields = ['fullname', 'nationality', 'gender']
    if 'date_of_birth' in columns:
        fields.append('date_of_birth')
    table = sa.table('colab', *(sa.column(name) for name in columns))
    query = model.Session.query(*(table.c[name] for name in fields)).filter(
        table.c.wins_username == user.name,
        sa.func.lower(sa.func.trim(table.c.email)) == user.email.strip().lower())
    if 'deleted_at' in columns:
        query = query.filter(table.c.deleted_at.is_(None))
    row = query.order_by(table.c.created_date.desc().nullslast(), table.c.id.desc()).first()
    return dict(zip(fields, row)) if row else {}
