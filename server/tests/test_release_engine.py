"""Tests for the release engine."""

import pytest
from unittest.mock import Mock, AsyncMock

from mad_api.release_engine import ReleaseEngine, Release, ReleaseStep


class TestReleaseEngine:
    """Test cases for the ReleaseEngine class."""
    
    def test_create_release_engine(self):
        """Test that we can create a ReleaseEngine instance."""
        # Create mock dependencies
        store = Mock()
        bus = Mock()
        approvals = Mock()
        settings = Mock()
        
        # Create the engine
        engine = ReleaseEngine(store, bus, approvals, settings)
        
        # Verify it was created successfully
        assert engine is not None
        assert engine.store == store
        assert engine.bus == bus
        assert engine.approvals == approvals
        assert engine.s == settings
    
    def test_release_step_enum(self):
        """Test that all release steps are defined correctly."""
        # Test that all expected steps exist
        expected_steps = [
            ReleaseStep.REQUEST,
            ReleaseStep.RESOLVE_COMMIT,
            ReleaseStep.BUILD,
            ReleaseStep.TEST,
            ReleaseStep.SCAN,
            ReleaseStep.PUBLISH_ARTIFACT,
            ReleaseStep.DEPLOY_DEV,
            ReleaseStep.VERIFY_DEV,
            ReleaseStep.DEPLOY_QA,
            ReleaseStep.VERIFY_QA,
            ReleaseStep.APPROVE_PROD,
            ReleaseStep.DEPLOY_PROD,
            ReleaseStep.VERIFY_PROD,
            ReleaseStep.CLOSE_OR_ROLLBACK
        ]
        
        # Verify all steps are present
        for step in expected_steps:
            assert step is not None
            
    def test_release_model(self):
        """Test that the Release model works correctly."""
        # Create a sample release
        release = Release(
            id="test-release-123",
            goal_id="test-goal-456",
            owner_id="test-owner-789",
            version="1.0.0",
            commit_hash="abc123def456",
            environment="development",
            status="pending"
        )
        
        # Verify the release was created correctly
        assert release.id == "test-release-123"
        assert release.goal_id == "test-goal-456"
        assert release.owner_id == "test-owner-789"
        assert release.version == "1.0.0"
        assert release.commit_hash == "abc123def456"
        assert release.environment == "development"
        assert release.status == "pending"
        assert release.steps == {}