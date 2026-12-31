import datetime
from unittest.mock import MagicMock

import pytest
import requests

from src.api_client import APIClient, paginate_api
from src.file_ops import FileOperations, cleanup_empty_directories
from src.scheduler import TaskScheduler, run_once
from src.scraper import WebScraper


def response(status=200, payload=None):
    resp = MagicMock(status_code=status)
    resp.json.return_value = payload or {}
    return resp


@pytest.fixture
def client():
    api = APIClient("https://api.example.com/", api_key="token", rate_limit=1000)
    api.session = MagicMock()
    return api


def test_client_sets_auth_header():
    api = APIClient("https://api.example.com", api_key="abc")
    assert api.session.headers["Authorization"] == "Bearer abc"


def test_get_builds_url_and_returns_json(client):
    client.session.get.return_value = response(payload={"id": 1})
    assert client.get("/items/1", params={"q": "x"}) == {"id": 1}
    client.session.get.assert_called_once_with(
        "https://api.example.com/items/1", params={"q": "x"}, timeout=30
    )


def test_error_statuses(client):
    client.session.post.return_value = response(status=400)
    client.session.delete.return_value = response(status=204)
    assert client.post("items", {"a": 1}) == {"error": "Status 400"}
    assert client.delete("items/1") == {"success": True}


def test_paginate_follows_total_pages(client):
    client.session.get.side_effect = [
        response(payload={"data": [1, 2], "total_pages": 2}),
        response(payload={"data": [3], "total_pages": 2}),
    ]
    assert paginate_api(client, "items") == [1, 2, 3]


def test_paginate_without_total_pages_stops_on_empty_page(client):
    client.session.get.side_effect = [
        response(payload={"data": [1]}),
        response(payload={"data": [2]}),
        response(payload={"data": []}),
    ]
    assert paginate_api(client, "items") == [1, 2]


@pytest.fixture
def tree(tmp_path):
    (tmp_path / "a.txt").write_text("a")
    (tmp_path / "b.log").write_text("b")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "c.txt").write_text("c")
    return tmp_path


def test_list_files(tree):
    ops = FileOperations(str(tree))
    assert {p.split("/")[-1] for p in ops.list_files("*.txt")} == {"a.txt"}
    assert len(ops.list_files("*.txt", recursive=True)) == 2


def test_copy_move_and_rename(tree, tmp_path_factory):
    ops = FileOperations()
    dest = tmp_path_factory.mktemp("dest")
    copied = ops.copy_files(str(tree), str(dest / "copy"), "*.txt")
    assert len(copied) == 1 and (tree / "a.txt").exists()

    moved = ops.move_files(str(tree), str(dest / "moved"), "*.log")
    assert len(moved) == 1 and not (tree / "b.log").exists()

    renames = ops.batch_rename(str(dest / "copy"), "*.txt", ".md")
    assert renames[0][1].endswith("a.md")


def test_create_structure_and_stats(tmp_path):
    ops = FileOperations()
    ops.create_directory_structure(
        str(tmp_path / "proj"), {"src": {"main.py": "print(1)"}, "README": "hi"}
    )
    stats = ops.get_file_stats(str(tmp_path / "proj" / "src" / "main.py"))
    assert stats["size"] == len("print(1)")
    assert stats["is_file"] and not stats["is_dir"]


def test_cleanup_empty_directories_keeps_root(tmp_path):
    (tmp_path / "a" / "b").mkdir(parents=True)
    (tmp_path / "keep").mkdir()
    (tmp_path / "keep" / "f.txt").write_text("x")

    assert cleanup_empty_directories(str(tmp_path)) == 2
    assert tmp_path.exists()
    assert not (tmp_path / "a").exists()
    assert (tmp_path / "keep").exists()


def test_scheduler_runs_due_tasks_independently():
    calls = []
    first, second = TaskScheduler(), TaskScheduler()
    first.add_task(lambda: calls.append("first"), interval=1)
    second.add_task(lambda: calls.append("second"), interval=1)
    past = datetime.datetime.now() - datetime.timedelta(seconds=5)
    first._scheduler.jobs[0].next_run = past
    second._scheduler.jobs[0].next_run = past

    first.run_pending()
    assert calls == ["first"]

    first.clear_tasks()
    first.run_pending()
    second.run_pending()
    assert calls == ["first", "second"]
    assert first.tasks == []


def test_scheduler_rejects_unknown_unit():
    with pytest.raises(ValueError):
        TaskScheduler().add_task(print, 1, unit="weeks")
    with pytest.raises(ValueError):
        TaskScheduler().add_task(print, 0)


def test_scheduler_non_blocking_start_and_stop():
    sched = TaskScheduler()
    sched.start(blocking=False)
    assert sched.running
    sched.stop()
    assert not sched.running


def test_run_once():
    calls = []
    run_once(lambda: calls.append(1))
    assert calls == [1]


HTML = """
<html><head><title>Demo</title></head><body>
<h2 class="item">One</h2><h2 class="item">Two</h2>
<a href="https://a.com">A</a><a href="/relative">R</a>
<table><tr><th>Name</th><th>Age</th></tr><tr><td>Ann</td><td>30</td></tr></table>
</body></html>
"""


@pytest.fixture
def scraper():
    s = WebScraper()
    s.fetch_page = MagicMock(return_value=HTML)
    return s


def test_scrape_page_with_and_without_selectors(scraper):
    assert scraper.scrape_page("u", {"items": ".item"})["items"] == ["One", "Two"]
    assert scraper.scrape_page("u")["title"] == "Demo"


def test_scrape_links_and_table(scraper):
    assert scraper.scrape_links("u") == ["https://a.com"]
    assert scraper.scrape_table("u") == [{"Name": "Ann", "Age": "30"}]


def test_fetch_failure_is_handled():
    s = WebScraper()
    s.session = MagicMock()
    s.session.get.side_effect = requests.ConnectionError()
    assert s.fetch_page("https://x") is None
    assert s.scrape_page("https://x") == {"error": "Failed to fetch page"}
    assert s.scrape_links("https://x") == []
