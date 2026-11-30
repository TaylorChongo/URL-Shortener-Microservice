from types import SimpleNamespace

from app.routers import urls as url_routes


def test_delete_locks_link_before_changing_it():
    link = SimpleNamespace(is_active=True)

    class FakeURLs:
        def __init__(self) -> None:
            self.for_update = False

        def get_for_user(self, user_id, code, for_update=False):
            self.for_update = for_update
            return link

        def update(self, url, changes, tags):
            pass

    repository = FakeURLs()
    user = SimpleNamespace(id=1, tier="free")

    response = url_routes.delete_url(
        short_code="abc123",
        permanent=False,
        current_user=user,
        urls=repository,
    )

    assert response.status_code == 204
    assert repository.for_update is True
