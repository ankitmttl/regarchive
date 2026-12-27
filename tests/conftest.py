"""The India runner's workflow (self-hosted Mac/Windows) lives in the private repo ankitmttl/regscraper;
its structure tests run there. Here the scrape workflow is the hosted shard workflow (tests/test_public_workflow.py)."""
import pytest

PRIVATE_WORKFLOW_TESTS = {
    "test_checkout_uses_branch_tip_not_trigger_sha", "test_commit_step_recovers_from_conflicting_push",
    "test_headless_browser_installed_for_backlog_runs_too", "test_index_published_in_own_job_without_clobbering",
    "test_post_steps_need_a_checkout", "test_mac_kept_awake_for_whole_job", "test_rescue_runs_before_checkout",
    "test_lost_slice_work_is_pushed_even_after_another_push", "test_clean_workspace_or_no_checkout_does_nothing",
    "test_test_workflow_does_not_share_the_scrape_checkout",
}


def pytest_collection_modifyitems(config, items):
    skip = pytest.mark.skip(reason="tests the India runner workflow, which lives in the private repo")
    for item in items:
        if item.name in PRIVATE_WORKFLOW_TESTS:
            item.add_marker(skip)
