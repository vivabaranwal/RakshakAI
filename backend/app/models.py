import uuid
from datetime import datetime, timezone

from sqlalchemy import (
    Column, Integer, String, Float, Boolean, JSON, ForeignKey, DateTime, Text, LargeBinary,
)
from sqlalchemy.orm import deferred, relationship
from sqlalchemy.sql import func

from .database import Base


def new_public_id() -> str:
    return uuid.uuid4().hex


def _utcnow():
    return datetime.now(timezone.utc)


class Document(Base):
    __tablename__ = "documents"

    id = Column(Integer, primary_key=True, index=True)  # internal only, never sent to clients
    public_id = Column(String(32), unique=True, index=True, default=new_public_id)
    title = Column(String, index=True)
    mode = Column(String, default="Personal")           # Personal | Enterprise | Govt
    status = Column(String, default="PENDING")          # PENDING|PROCESSING|COMPLETED|FAILED
    progress = Column(String, nullable=True)            # shown while PROCESSING
    error_message = Column(String, nullable=True)
    risk_score = Column(Float, default=0.0)
    analysis_summary = Column(String, nullable=True)
    created_at = Column(DateTime(timezone=True), default=_utcnow, server_default=func.now())
    ocr_pages = Column(Integer, default=0)
    ocr_confidence = Column(Float, nullable=True)       # 0-100, average over OCR'd words
    # Deferred so a status poll does not load the whole file.
    pdf_bytes = deferred(Column(LargeBinary, nullable=True))
    extracted_text = deferred(Column(Text, nullable=True))

    clauses = relationship(
        "Clause", back_populates="document", cascade="all, delete-orphan"
    )


class Clause(Base):
    __tablename__ = "clauses"

    id = Column(Integer, primary_key=True, index=True)
    document_id = Column(Integer, ForeignKey("documents.id"), index=True)
    clause_type = Column(String)
    severity = Column(String, default="CAUTION")        # FRAUD | ALERT | CAUTION
    content = Column(Text)
    legal_basis = Column(Text, nullable=True)           # Indian statute / precedent
    suggested_clause = Column(Text, nullable=True)      # corrected replacement wording
    bounding_box = Column(JSON)                         # {x1,y1,x2,y2,width,height}
    page = Column(Integer, default=1)
    fairness_score = Column(Integer, default=50)
    plain_explanation = Column(Text, nullable=True)
    is_red_flag = Column(Boolean, default=False)

    document = relationship("Document", back_populates="clauses")
