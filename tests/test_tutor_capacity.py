"""Admission queue cancellation and timeout regressions."""

import asyncio
import unittest

from axiom.tutor_capacity import TutorBusy, TutorCapacity


class TutorCapacityTests(unittest.IsolatedAsyncioTestCase):
    async def test_rejects_full_queue_and_recovers_after_cancellation(self):
        capacity = TutorCapacity(concurrency=1, queue_size=1, wait_seconds=5)
        entered = asyncio.Event()

        async def wait_for_slot():
            entered.set()
            async with capacity.reserve():
                pass

        async with capacity.reserve():
            queued = asyncio.create_task(wait_for_slot())
            try:
                await asyncio.wait_for(entered.wait(), 1)
                self.assertEqual((capacity.active, capacity.waiting), (1, 1))
                with self.assertRaises(TutorBusy):
                    async with capacity.reserve():
                        self.fail("The full queue admitted an additional request")
            finally:
                queued.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await queued
            self.assertEqual((capacity.active, capacity.waiting), (1, 0))
        async with capacity.reserve():
            self.assertEqual(capacity.active, 1)
        self.assertEqual(capacity.active, 0)

    async def test_queue_deadline_does_not_interrupt_active_work(self):
        capacity = TutorCapacity(concurrency=1, queue_size=1, wait_seconds=0.02)

        async def try_slot():
            async with capacity.reserve():
                self.fail("An expired request ran")

        async with capacity.reserve():
            with self.assertRaises(TutorBusy):
                await asyncio.create_task(try_slot())
            self.assertEqual((capacity.active, capacity.waiting), (1, 0))
        self.assertEqual(capacity.active, 0)
