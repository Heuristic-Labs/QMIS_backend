import uuid
from datetime import datetime

from sqlalchemy import DateTime, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, utcnow


class EsslDeviceRequest(Base):
    """Raw eSSL/ZKTeco /iclock request log for pilot debugging.

    Diagnostic only, not business data: devices are identified by serial before any campus is
    resolved, and unknown serials are logged too. Request headers are never stored. Bodies hold
    device PINs, so they are capped at 10 KB and rows are purged after
    ESSL_REQUEST_LOG_RETENTION_DAYS (services.essl_request_log).
    """

    __tablename__ = "essl_device_requests"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False, index=True)
    method: Mapped[str] = mapped_column(String(8), nullable=False)
    path: Mapped[str] = mapped_column(String(200), nullable=False)
    query_string: Mapped[str] = mapped_column(String(1000), nullable=False, default="")
    device_sn: Mapped[str] = mapped_column(String(64), nullable=False, default="", index=True)
    body: Mapped[str] = mapped_column(Text, nullable=False, default="")
    body_bytes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    response_status: Mapped[int] = mapped_column(Integer, nullable=False)
    note: Mapped[str] = mapped_column(String(200), nullable=False, default="")
