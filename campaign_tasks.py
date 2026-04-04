import asyncio
import logging

logger = logging.getLogger("campaign_tasks")


class CampaignTaskRegistry:
    def __init__(self):
        self._tasks: dict[str, asyncio.Task] = {}

    def register(self, campaign_id: str, task: asyncio.Task):
        """Register a new task for a campaign, cancelling any existing one first."""
        self.cancel(campaign_id)
        self._tasks[campaign_id] = task
        logger.info(f"[registry] Registered task for campaign {campaign_id}")

    def cancel(self, campaign_id: str):
        """Cancel the running task for a campaign if one exists."""
        task = self._tasks.pop(campaign_id, None)
        if task and not task.done():
            task.cancel()
            logger.info(f"[registry] Cancelled task for campaign {campaign_id}")

    def is_running(self, campaign_id: str) -> bool:
        task = self._tasks.get(campaign_id)
        return task is not None and not task.done()

    def cancel_all(self):
        """Cancel all tracked tasks (e.g. on shutdown)."""
        for cid in list(self._tasks.keys()):
            self.cancel(cid)


# Singleton — import this everywhere
task_registry = CampaignTaskRegistry()
