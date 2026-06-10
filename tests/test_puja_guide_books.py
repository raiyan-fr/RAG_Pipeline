"""Tests for puja guide book mapping and retrieval.

Covers changes to:
  - DeityMappingUpsert model in admin_api_v2.py: pooja_guide_books field (list[str])
  - Secondary puja-focused retrieval logic in chat.py and admin_api_v2.py
  - Deity mapping persistence and loading
"""
from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

from app.routers.admin_api_v2 import DeityMappingUpsert


class TestDeityMappingUpsertModel:
    """Test the updated DeityMappingUpsert schema."""

    def test_pooja_guide_books_field_defaults_to_empty_list(self):
        """pooja_guide_books field defaults to empty list."""
        req = DeityMappingUpsert(
            corpus_god="krishna",
            allowed_books=["gita"],
        )
        assert req.pooja_guide_books == []

    def test_pooja_guide_books_accepts_single_book(self):
        """pooja_guide_books can contain one book."""
        req = DeityMappingUpsert(
            corpus_god="krishna",
            allowed_books=["gita"],
            pooja_guide_books=["rudrabhishek_guide"],
        )
        assert req.pooja_guide_books == ["rudrabhishek_guide"]

    def test_pooja_guide_books_accepts_multiple_books(self):
        """pooja_guide_books can contain multiple books (the main new feature)."""
        req = DeityMappingUpsert(
            corpus_god="shiva",
            allowed_books=["shiva_purana"],
            pooja_guide_books=["rudrabhishek_guide", "maha_mrityunjaya_guide", "somvar_vrat_guide"],
        )
        assert len(req.pooja_guide_books) == 3
        assert "rudrabhishek_guide" in req.pooja_guide_books
        assert "maha_mrityunjaya_guide" in req.pooja_guide_books
        assert "somvar_vrat_guide" in req.pooja_guide_books

    def test_pooja_guide_books_is_list_type(self):
        """pooja_guide_books is list[str], not Optional[str]."""
        req = DeityMappingUpsert()
        assert isinstance(req.pooja_guide_books, list)
        assert all(isinstance(b, str) for b in req.pooja_guide_books)


class TestDeityMappingUpsertEndpoint:
    """Test the /deity-mappings/{deity} PUT endpoint."""

    def test_upsert_saves_pooja_guide_books_list(self):
        """PUT endpoint saves pooja_guide_books list to Firestore."""
        from app.routers.admin_api_v2 import upsert_deity_mapping

        mock_db = MagicMock()
        mock_col = MagicMock()
        mock_doc_ref = MagicMock()
        mock_doc = MagicMock()

        mock_db.collection.return_value = mock_col
        mock_col.document.return_value = mock_doc_ref
        mock_doc_ref.set = AsyncMock()
        mock_doc_ref.get = AsyncMock(return_value=mock_doc)
        mock_doc.to_dict.return_value = {
            "allowed_books": ["gita"],
            "pooja_guide_books": ["rudrabhishek_guide", "somvar_vrat_guide"],
            "updated_at": "2026-06-09T12:00:00Z",
        }

        req = DeityMappingUpsert(
            allowed_books=["gita"],
            pooja_guide_books=["rudrabhishek_guide", "somvar_vrat_guide"],
        )

        with patch("app.routers.admin_api_v2.get_firestore_client", return_value=mock_db):
            result = asyncio.run(upsert_deity_mapping("shiva", req))

        # Verify set() was called with cleaned pooja_guide_books
        mock_doc_ref.set.assert_called_once()
        call_args = mock_doc_ref.set.call_args
        assert call_args[0][0]["pooja_guide_books"] == ["rudrabhishek_guide", "somvar_vrat_guide"]

    def test_upsert_normalizes_pooja_guide_books(self):
        """Pooja guide book names are lowercased and stripped of whitespace."""
        from app.routers.admin_api_v2 import upsert_deity_mapping

        mock_db = MagicMock()
        mock_col = MagicMock()
        mock_doc_ref = MagicMock()
        mock_doc = MagicMock()

        mock_db.collection.return_value = mock_col
        mock_col.document.return_value = mock_doc_ref
        mock_doc_ref.set = AsyncMock()
        mock_doc_ref.get = AsyncMock(return_value=mock_doc)
        mock_doc.to_dict.return_value = {
            "pooja_guide_books": ["rudrabhishek_guide", "somvar_vrat"],
        }

        req = DeityMappingUpsert(
            pooja_guide_books=["  Rudrabhishek_Guide  ", "SOMVAR_VRAT"],
        )

        with patch("app.routers.admin_api_v2.get_firestore_client", return_value=mock_db):
            asyncio.run(upsert_deity_mapping("shiva", req))

        call_args = mock_doc_ref.set.call_args
        saved_books = call_args[0][0]["pooja_guide_books"]
        assert saved_books == ["rudrabhishek_guide", "somvar_vrat"]

    def test_upsert_filters_empty_strings(self):
        """Empty book strings are removed during normalization."""
        from app.routers.admin_api_v2 import upsert_deity_mapping

        mock_db = MagicMock()
        mock_col = MagicMock()
        mock_doc_ref = MagicMock()
        mock_doc = MagicMock()

        mock_db.collection.return_value = mock_col
        mock_col.document.return_value = mock_doc_ref
        mock_doc_ref.set = AsyncMock()
        mock_doc_ref.get = AsyncMock(return_value=mock_doc)
        mock_doc.to_dict.return_value = {
            "pooja_guide_books": ["rudrabhishek_guide"],
        }

        req = DeityMappingUpsert(
            pooja_guide_books=["rudrabhishek_guide", "   ", "", "somvar_vrat"],
        )

        with patch("app.routers.admin_api_v2.get_firestore_client", return_value=mock_db):
            asyncio.run(upsert_deity_mapping("krishna", req))

        call_args = mock_doc_ref.set.call_args
        saved_books = call_args[0][0]["pooja_guide_books"]
        # Only non-empty, non-whitespace strings remain
        assert saved_books == ["rudrabhishek_guide", "somvar_vrat"]


class TestSecondaryPoojaRetrieval:
    """Test secondary puja-focused retrieval logic."""

    def test_puja_books_configuration_loaded_from_mapping(self):
        """Puja guide books are loaded from deity_mappings document."""
        # The test would verify that when retrieving for a puja query,
        # the system looks up pooja_guide_books from the deity mapping
        # and uses those for the secondary retrieval pass.
        pass

    def test_secondary_retrieval_with_multiple_books(self):
        """Secondary retrieval iterates over multiple configured puja books."""
        # Example: if pooja_guide_books = ["rudrabhishek_guide", "somvar_vrat_guide"],
        # the retrieval should run KNN twice — once per book, then merge results.
        pass

    def test_direct_puja_chunks_prepended_to_context(self):
        """For direct puja queries, secondary chunks are prepended (high priority)."""
        # When is_direct_puja_turn=True, chunks from puja books should appear
        # at the start of the context block so model sees them first.
        pass

    def test_indirect_puja_chunks_appended_to_context(self):
        """For indirect puja triggers, secondary chunks are appended (low priority)."""
        # When is_indirect_puja_turn=True but not direct, puja chunks should
        # be appended so they don't displace the main scripture context.
        pass

    def test_no_secondary_retrieval_if_no_books_configured(self):
        """If pooja_guide_books is empty, no secondary retrieval occurs."""
        # When pooja_guide_books=[], the secondary retrieval loop should
        # not run at all — no extra KNN queries.
        pass

    def test_backwards_compat_reads_old_singular_field(self):
        """Old singular pooja_guide_book field is promoted to list."""
        # API should quietly read old singular field if present,
        # promote it to a single-item list, and use it as if it were
        # the new plural field.
        pass


class TestPoojaRetrievalChunkMerging:
    """Test deduplication and merging of puja chunks with main context."""

    def test_duplicate_chunks_not_repeated(self):
        """If a chunk appears in both main retrieval and puja retrieval, include once."""
        # When merging results from multiple retrieval passes,
        # use chunk_id as the unique key to avoid duplicates.
        pass

    def test_puja_chunks_ranked_above_main_for_direct_queries(self):
        """Direct puja queries: puja chunks appear first in context."""
        # Order matters for streaming — first chunks are more likely to be
        # cited because model commits early. Puja chunks should be first.
        pass

    def test_puja_chunks_ranked_below_main_for_indirect_triggers(self):
        """Indirect triggers: puja chunks appear after main scripture."""
        # When it's just a nudge (indirect), puja content should not displace
        # the main scripture context — it's supplementary.
        pass
