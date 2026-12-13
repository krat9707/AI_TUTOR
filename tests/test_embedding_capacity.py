"""Check bounded embedding requests without external providers."""

import os
import unittest
from threading import Event
from unittest.mock import patch

import numpy as np

from axiom.ai import embeddings
from axiom.ai.retrieval import RAGHelper


class EmbeddingCapacityTests(unittest.TestCase):
    def test_batch_completion_order_preserves_source_order(self):
        later = Event()

        def finish(batch, *_):
            if batch == ["1", "2"]:
                self.assertTrue(later.wait(timeout=3))
            else:
                later.set()
            return np.array([[float(value)] * embeddings.DIMENSIONS for value in batch], dtype=np.float32)

        with (patch.object(embeddings, "BATCH_SIZE", 2), patch.object(embeddings, "_BATCH_CONCURRENCY", 2),
              patch.object(embeddings, "_embed_batch", side_effect=finish)):
            result = embeddings.embed_chunks(["1", "2", "3", "4", "5"], "fixture")
        self.assertEqual(result[:, 0].tolist(), [1, 2, 3, 4, 5])

    def test_failed_window_does_not_submit_later_batches(self):
        with (patch.object(embeddings, "BATCH_SIZE", 2), patch.object(embeddings, "_BATCH_CONCURRENCY", 2),
              patch.object(embeddings, "_embed_batch", return_value=None) as embed):
            self.assertIsNone(embeddings.embed_chunks(["content"] * 200, "fixture"))
        self.assertGreaterEqual(embed.call_count, 1)
        self.assertLessEqual(embed.call_count, 2)

    def test_large_sources_keep_their_full_text_and_use_lexical_search(self):
        source = "First, collect your notes. " * 210 + "The mitochondria supply energy to the cell."
        with (patch.dict(os.environ, {"AXIOM_MAX_EMBEDDING_CHUNKS": "2"}),
              patch("axiom.ai.retrieval.embed_chunks") as document, patch("axiom.ai.retrieval.embed_query") as query,
              patch("axiom.ai.retrieval.rerank", return_value=None) as rerank):
            helper = RAGHelper()
            helper.load_raw(source)
            self.assertGreater(helper.count(), 2)
            self.assertEqual(helper.source_text, source)
            self.assertIn("mitochondria", helper.query("What do the mitochondria do?", k=1)[0])
            self.assertLessEqual(len(rerank.call_args.args[1]), 2)
        document.assert_not_called()
        query.assert_not_called()
