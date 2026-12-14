from typing import Any, Optional
from pydantic import BaseModel, ConfigDict, Field


class Device(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)

    id: str
    type: str
    name: Optional[str] = None
    x: Optional[float] = None
    y: Optional[float] = None
    ip_address: Optional[str] = None
    gateway: Optional[str] = None


class Link(BaseModel):
    source: str
    target: str
    source_ip: Optional[str] = None
    source_subnet: Optional[str] = None
    target_ip: Optional[str] = None
    target_subnet: Optional[str] = None
    cost: Optional[int] = Field(default=1, ge=1, le=65535)
    bandwidth: Optional[float] = Field(default=None, gt=0, le=100000)
    latency: Optional[float] = Field(default=None, ge=0, le=600000)
    loss_probability: Optional[float] = Field(default=None, ge=0, le=100)


class Topology(BaseModel):
    devices: list[Device]
    links: list[Link]
    auto_ip: bool = True


class UploadTopologyRequest(BaseModel):
    topology: Topology


class UploadTopologyResponse(BaseModel):
    status: str
    topology_id: str
    validation: dict


class RouteRecommendationRequest(BaseModel):
    topology_id: str
    source: str
    destination: str


class RouteRecommendationResponse(BaseModel):
    algorithm: str
    best_route: list[str]
    latency: Optional[float] = None
    confidence: int
    hop_count: int
    total_cost: int
    metrics: dict
    path: list[str] = []
    model: str = "RandomForestClassifier"
    quality_score: float = 0.0
    path_ranking: list[dict] = []
    measurement_basis: str = "canvas topology"
    measurement_note: str = ""
    training_basis: str = "unknown"
    margin: float = 0.0
    measured: Optional[dict] = None


class MeasureRequest(BaseModel):
    source: str
    destination: str
    count: int = Field(default=5, ge=1, le=50)
    skip_traceroute: bool = False
    duration: float = Field(default=2.0, ge=0.2, le=30.0)


class RawPingRequest(BaseModel):
    """Raw ping request."""

    device: str
    target: str
    count: int = Field(default=5, ge=1, le=20)


class LiveAnalyticsRequest(BaseModel):
    source: str = "R1"
    destination: str = "R11"
    max_pairs: int = Field(default=12, ge=1, le=200)
    method: str = "ospf"
    packet_count: int = Field(default=12, ge=1, le=50)
    include_convergence: bool = False


class RouteSteerRequest(BaseModel):
    """Route steer request."""

    source: str
    destination: str
    method: str = "ai"
    apply: bool = True


class DeployRequest(BaseModel):
    """Deploy request."""

    topology: dict[str, Any]
    wait_seconds: float = Field(default=90.0, ge=0.0, le=600.0)


class TrafficRequest(BaseModel):
    """Traffic request."""

    device: str
    interval: float = Field(default=0.2, ge=0.2, le=60.0)
    running: bool = True


class OspfAreaRequest(BaseModel):
    """Ospf area request."""

    device: str
    interface: str
    area: str
    preview: bool = False


class ImpairRequest(BaseModel):
    device: str
    interface: str = "eth0"
    delay: Optional[float] = Field(default=None, ge=0, le=60000)       # ms
    loss: Optional[float] = Field(default=None, ge=0, le=100)          # %
    jitter: Optional[float] = Field(default=None, ge=0, le=60000)      # ms
    corrupt: Optional[float] = Field(default=None, ge=0, le=100)       # %
    duplicate: Optional[float] = Field(default=None, ge=0, le=100)     # %
    reorder: Optional[float] = Field(default=None, ge=0, le=100)       # %
    bandwidth: Optional[float] = Field(default=None, gt=0, le=100000)  # mbit (tbf)
    clear: bool = False


class LinkStateRequest(BaseModel):
    device: str
    interface: str = "eth0"
    up: bool = True


class ConvergenceRequest(BaseModel):
    source: str
    destination: str
    container: str | None = None
    interface: str | None = None
    timeout: float = Field(default=60.0, ge=5.0, le=300.0)
