from pydantic import BaseModel, Field, field_validator, model_validator
from typing import Optional
from uuid import UUID
from datetime import datetime
from app.models.models import VehicleType, RouteStatus, LocationSource, LocationStatus


# ── Shared primitives ──────────────────────────────────────────────────────────

class LatLng(BaseModel):
    lat: float = Field(..., ge=-90, le=90)
    lng: float = Field(..., ge=-180, le=180)


# ── Location schemas ───────────────────────────────────────────────────────────

class LocationRef(BaseModel):
    """
    How a request points at a physical place. Either:
      - an existing Trekk location (`location_id`), or
      - a new/unknown place: `name` + `lat` + `lng`.
    `name` is what people call the place; it is kept as an alias of the
    shared Location, so the same place can carry many local names.
    """
    location_id: Optional[UUID] = None
    name: Optional[str] = Field(None, max_length=255)
    lat: Optional[float] = Field(None, ge=-90, le=90)
    lng: Optional[float] = Field(None, ge=-180, le=180)
    google_place_id: Optional[str] = Field(None, max_length=255)
    source: LocationSource = LocationSource.manual

    @field_validator("name")
    @classmethod
    def strip_name(cls, v: Optional[str]):
        if v is None:
            return v
        v = v.strip()
        if not v:
            raise ValueError("Give this place a name")
        return v

    @model_validator(mode="after")
    def need_id_or_coords(self):
        if self.location_id is None:
            if not self.name:
                raise ValueError("Give this place a name")
            if self.lat is None or self.lng is None:
                raise ValueError("Pick this place's location")
        return self


class LocationCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=255)
    lat: float = Field(..., ge=-90, le=90)
    lng: float = Field(..., ge=-180, le=180)
    google_place_id: Optional[str] = Field(None, max_length=255)
    landmark_description: Optional[str] = None
    source: LocationSource = LocationSource.manual

    @field_validator("name")
    @classmethod
    def strip_name(cls, v: str):
        v = v.strip()
        if not v:
            raise ValueError("Give this place a name")
        return v


class AliasCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=255)

    @field_validator("name")
    @classmethod
    def strip_name(cls, v: str):
        v = v.strip()
        if not v:
            raise ValueError("Name can't be empty")
        return v


class LocationOut(BaseModel):
    id: UUID
    preferred_name: str
    lat: float
    lng: float
    google_place_id: Optional[str] = None
    landmark_description: Optional[str] = None
    locality: Optional[str] = None
    source: LocationSource
    status: LocationStatus
    aliases: list[str] = []
    distance_m: Optional[float] = None   # only set by search when a bias point is given


# ── Waypoint schemas ───────────────────────────────────────────────────────────

class WaypointCreate(LocationRef):
    """
    An intermediate stop. Order = position in the `waypoints` list.
    The origin and destination are added by the backend, don't send them here.
    """
    is_drop_zone: bool = False
    zone_radius_m: int = Field(default=100, ge=10, le=1000)
    is_boarding_point: bool = False
    landmark_hint: Optional[str] = Field(None, max_length=255)


class WaypointOut(BaseModel):
    id: UUID
    location_id: Optional[UUID] = None
    name: str
    lat: float
    lng: float
    sequence_order: int
    is_drop_zone: bool
    zone_radius_m: Optional[int]
    is_boarding_point: bool
    landmark_hint: Optional[str]

    model_config = {"from_attributes": True}


# ── Route schemas ──────────────────────────────────────────────────────────────

class RouteCreate(BaseModel):
    """
    One direction of travel: start → (optional stops, in order) → end.
    The backend turns origin and destination into the first and last waypoints.
    """
    vehicle_type: VehicleType
    origin: LocationRef
    destination: LocationRef
    typical_fare_ngn: Optional[int] = Field(None, ge=0, le=100000)
    notes: Optional[str] = None
    waypoints: list[WaypointCreate] = Field(default_factory=list, max_length=30)
    # True = the same vehicle also goes back the same way. The backend then
    # saves a second route: end -> same stops in reverse -> start.
    also_return: bool = False


class RouteOut(BaseModel):
    id: UUID
    vehicle_type: VehicleType
    status: RouteStatus
    origin_name: str
    destination_name: str
    origin_lat: float
    origin_lng: float
    destination_lat: float
    destination_lng: float
    typical_fare_ngn: Optional[int]
    verification_count: int
    notes: Optional[str]
    created_at: datetime
    waypoints: list[WaypointOut] = []
    # Only filled in when a route is created with also_return:
    #   "none" | "created" | "already_exists"
    return_route_id: Optional[UUID] = None
    return_status: str = "none"

    model_config = {"from_attributes": True}


class RouteListItem(BaseModel):
    """Lighter version for list views — no waypoints"""
    id: UUID
    vehicle_type: VehicleType
    status: RouteStatus
    origin_name: str
    destination_name: str
    typical_fare_ngn: Optional[int]
    verification_count: int

    model_config = {"from_attributes": True}


class AdminRouteListItem(RouteListItem):
    """Admin list row: adds the moderation numbers and creation time."""
    report_count: int
    created_at: datetime


class RouteDeleteRequest(BaseModel):
    ids: list[UUID] = Field(..., min_length=1, max_length=200)


class RoutesDeleted(BaseModel):
    deleted: int
    skipped: int = 0       # routes left alone because they are still active


class ReverseRouteInfo(BaseModel):
    """The way back for a route: the route going the opposite direction (if any)."""
    exists: bool
    route_id: Optional[UUID] = None
    origin_name: Optional[str] = None
    destination_name: Optional[str] = None
    status: Optional[RouteStatus] = None


class RouteDetailsUpdate(BaseModel):
    """
    Partial edit of a route's details. Only the fields you send are changed.
    Send `"typical_fare_ngn": null` or `"notes": null` to clear them.
    `vehicle_type` and `status` cannot be cleared.
    """
    vehicle_type: Optional[VehicleType] = None
    typical_fare_ngn: Optional[int] = Field(None, ge=0, le=100000)
    notes: Optional[str] = None
    status: Optional[RouteStatus] = None


class RouteStopsUpdate(BaseModel):
    """
    Replace a route's whole stop sequence: start -> (stops, in order) -> end.
    Same shape as the stops part of RouteCreate. The backend keeps the start
    and end as the first and last waypoints.
    """
    origin: LocationRef
    destination: LocationRef
    waypoints: list[WaypointCreate] = Field(default_factory=list, max_length=30)


# ── Journey search schemas ─────────────────────────────────────────────────────

class JourneySearchRequest(BaseModel):
    origin_lat: float
    origin_lng: float
    destination_lat: float
    destination_lng: float
    # Optional: text names for display
    origin_name: Optional[str] = None
    destination_name: Optional[str] = None


class JourneyLeg(BaseModel):
    """
    One segment of a journey.
    type: walk | board | ride | alight | arrive
    """
    type: str                           # "walk" | "board" | "ride" | "alight" | "arrive"
    instruction: str                    # Human-readable direction
    sub: Optional[str] = None          # Supporting detail
    distance_m: Optional[int] = None   # Walking distance
    duration_min: Optional[int] = None

    # For board/ride legs
    route_id: Optional[UUID] = None
    vehicle_type: Optional[VehicleType] = None
    board_at: Optional[str] = None     # Name of boarding stop
    alight_at: Optional[str] = None    # Name of alighting stop/zone
    fare_ngn: Optional[int] = None
    conductor_hint: Optional[str] = None  # What to tell the driver
    stop_id: Optional[UUID] = None     # ride legs: the stop where you get down (report it via /drops)
    landmark: Optional[str] = None     # Well-known place near this stop (from Google, saved once)

    # For drop zone legs (Case 3)
    is_mid_route_drop: bool = False
    drop_zone_name: Optional[str] = None

    # Navigation
    bearing: Optional[float] = None    # Direction to face (degrees)
    waypoint_lat: Optional[float] = None
    waypoint_lng: Optional[float] = None


class JourneyOption(BaseModel):
    """A complete journey from origin to destination"""
    legs: list[JourneyLeg]
    total_duration_min: int
    total_fare_ngn: int
    transfers: int                      # Number of vehicle changes
    label: Optional[str] = None        # e.g. "Fastest", "Cheapest"
    warning: Optional[str] = None      # e.g. "Longer walk than usual: about 9 min"


class JourneySearchResponse(BaseModel):
    origin_name: str
    destination_name: str
    options: list[JourneyOption]


# ── User / auth schemas ────────────────────────────────────────────────────────

class UserCreate(BaseModel):
    device_id: str = Field(..., min_length=10, max_length=255)
    display_name: Optional[str] = None


class UserOut(BaseModel):
    id: UUID
    display_name: Optional[str]
    contribution_count: int
    verification_count: int
    created_at: datetime

    model_config = {"from_attributes": True}


# ── Verification schemas ───────────────────────────────────────────────────────

class VerifyRouteRequest(BaseModel):
    is_report: bool = False
    note: Optional[str] = None