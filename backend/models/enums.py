"""Enumerations shared by models, schemas and agents.

They are stored as VARCHAR with a CHECK constraint (native_enum=False), which
keeps Alembic migrations simple when a value is added later.
"""

from __future__ import annotations

from enum import StrEnum


class UserRole(StrEnum):
    VIEWER = "viewer"
    OPERATOR = "operator"
    APPROVER = "approver"
    ADMIN = "admin"


class Severity(StrEnum):
    P1 = "P1"  # critical
    P2 = "P2"  # high
    P3 = "P3"  # medium
    P4 = "P4"  # low


class IncidentStatus(StrEnum):
    DETECTED = "detected"
    INVESTIGATING = "investigating"
    AWAITING_DIAGNOSTICS = "awaiting_diagnostics"
    AWAITING_APPROVAL = "awaiting_approval"
    REMEDIATING = "remediating"
    VERIFYING = "verifying"
    RESOLVED = "resolved"
    ESCALATED = "escalated"
    FAILED = "failed"


class RunMode(StrEnum):
    LIVE = "live"
    SYNTHETIC = "synthetic"
    REPLAY = "replay"


class ServiceImpact(StrEnum):
    PRIMARY = "primary"
    AFFECTED = "affected"


class AgentName(StrEnum):
    MONITORING = "monitoring"
    ANOMALY_DETECTION = "anomaly_detection"
    LOG_ANALYSIS = "log_analysis"
    RAG_KNOWLEDGE = "rag_knowledge"
    ROOT_CAUSE = "root_cause"
    REMEDIATION = "remediation"
    REPORTING = "reporting"
    PREDICTIVE_ANALYSIS = "predictive_analysis"


class ExecutionStatus(StrEnum):
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    WAITING_APPROVAL = "waiting_approval"


class EvidenceKind(StrEnum):
    METRIC = "metric"
    LOG = "log"
    ANOMALY = "anomaly"
    DIAGNOSTIC = "diagnostic"
    HISTORICAL = "historical"
    DOCUMENT = "document"
    DEPLOYMENT = "deployment"


class ActionTier(StrEnum):
    READ_ONLY = "read_only"
    LOW_RISK = "low_risk"
    HIGH_RISK = "high_risk"


class ActionStatus(StrEnum):
    PROPOSED = "proposed"
    PENDING_APPROVAL = "pending_approval"
    APPROVED = "approved"
    REJECTED = "rejected"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    TIMED_OUT = "timed_out"
    ROLLED_BACK = "rolled_back"


class ApprovalStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    EXPIRED = "expired"


class DeploymentStatus(StrEnum):
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    ROLLED_BACK = "rolled_back"


class RiskLevel(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class DocumentStatus(StrEnum):
    PROCESSING = "processing"
    INDEXED = "indexed"
    FAILED = "failed"


class DocumentType(StrEnum):
    RUNBOOK = "runbook"
    TROUBLESHOOTING = "troubleshooting"
    INFRASTRUCTURE = "infrastructure"
    API = "api"
    DATABASE = "database"
    INCIDENT_REPORT = "incident_report"
    RECOVERY = "recovery"
    OTHER = "other"


class RunbookStatus(StrEnum):
    PENDING_REVIEW = "pending_review"
    APPROVED = "approved"
    REJECTED = "rejected"


class ActorType(StrEnum):
    USER = "user"
    AGENT = "agent"
    SYSTEM = "system"
