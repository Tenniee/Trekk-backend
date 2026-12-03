import uuid
from datetime import datetime
from sqlalchemy import (
    Column, String, Integer, Float, Boolean,
    DateTime, ForeignKey, Text, UniqueConstraint, Enum as SAEnum
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import relationship
from geoalchemy2 import Geometry
import enum

from app.db.session import Base


class VehicleType(str, enum.Enum):
    danfo = "danfo"       # Yellow minibus
    keke = "keke"         # Tricycle (Keke NAPEP)
    okada = "okada"       # Motorcycle taxi
    bus = "bus"           # BRT / large bus
    ferry = "ferry"       # Lagos ferry


class RouteStatus(str, enum.Enum):
    pending = "pending"       # Just submitted, not verified
    active = "active"         # Enough verifications, shown in search
    inactive = "inactive"     # Route no longer operates
    flagged = "flagged"       # Reported as incorrect


class LocationSource(str, enum.Enum):
    """How the coordinates of a Location were identified (provenance)."""
    gps = "gps"               # Captured from the contributor's phone at the spot
    google = "google"         # Picked from a Google Places result
    map_pin = "map_pin"       # Dropped manually on a map
    manual = "manual"         # Typed name, coordinates from a fallback/geocoder
    seed = "seed"             # Backfilled from pre-existing route data


class LocationStatus(str, enum.Enum):
    pending = "pending"       # Created by a contributor, not yet confirmed
    confirmed = "confirmed"   # Confirmed by the community / moderators
    flagged = "flagged"       # Reported as wrong; hidden from search and reuse


class User(Base):
    __tablename__ = "users"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    device_id = Column(String(255), unique=True, nullable=False, index=True)
    display_name = Column(String(100), nullable=True)
    phone = Column(String(20), unique=True, nullable=True, index=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    contribution_count = Column(Integer, default=0, nullable=False)
    verification_count = Column(Integer, default=0, nullable=False)

    routes = relationship("Route", back_populates="contributor")
    verifications = relationship("RouteVerification", back_populates="user")


class Location(Base):
    """
    One physical place, one identity.

    Routes/waypoints that stop at the same place point at the same Location,
    even if contributors call it different things ("Jojo", "Fadeyi",
    "Fadeyi Bus Stop"). The other names live in LocationAlias.
    """
    __tablename__ = "locations"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    preferred_name = Column(String(255), nullable=False, index=True)
    geom = Column(Geometry("POINT", srid=4326), nullable=False)

    google_place_id = Column(String(255), nullable=True, index=True)
    landmark_description = Column(Text, nullable=True)
    locality = Column(String(100), nullable=True)

    source = Column(SAEnum(LocationSource), default=LocationSource.manual, nullable=False)
    status = Column(SAEnum(LocationStatus), default=LocationStatus.pending, nullable=False, index=True)

    created_by = Column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    aliases = relationship(
        "LocationAlias",
        back_populates="location",
        order_by="LocationAlias.name",
        cascade="all, delete-orphan",
    )
    waypoints = relationship("Waypoint", back_populates="location")


class LocationAlias(Base):
    """Another name people use for a Location."""
    __tablename__ = "location_aliases"
    __table_args__ = (
        UniqueConstraint("location_id", "name_normalized", name="uq_location_alias_name"),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    location_id = Column(UUID(as_uuid=True), ForeignKey("locations.id", ondelete="CASCADE"), nullable=False, index=True)

    name = Column(String(255), nullable=False)                      # as the contributor typed it
    name_normalized = Column(String(255), nullable=False, index=True)  # lowercase, single-spaced

    contributed_by = Column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=True)
    verified = Column(Boolean, default=False, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)

    location = relationship("Location", back_populates="aliases")


class Route(Base):
    """
    A vehicle route from one point to another.
    The route's full path is captured through its ordered Waypoints.

    Key insight: a route is NOT just origin → destination.
    It's a sequence of zones/stops the vehicle passes through.
    Any of those zones can be a boarding or alighting point.

    One Route = one direction of travel. The way back is a separate Route.
    """
    __tablename__ = "routes"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    vehicle_type = Column(SAEnum(VehicleType), nullable=False, index=True)
    status = Column(SAEnum(RouteStatus), default=RouteStatus.pending, nullable=False, index=True)

    # Human-readable names for origin and destination
    origin_name = Column(String(255), nullable=False)
    destination_name = Column(String(255), nullable=False)

    # PostGIS geometry points for origin and destination
    # SRID 4326 = standard GPS lat/lng (WGS84)
    origin_geom = Column(Geometry("POINT", srid=4326), nullable=False)
    destination_geom = Column(Geometry("POINT", srid=4326), nullable=False)

    # Fare info
    typical_fare_ngn = Column(Integer, nullable=True)   # in Naira

    # Social proof
    verification_count = Column(Integer, default=0, nullable=False)
    report_count = Column(Integer, default=0, nullable=False)

    # Meta
    contributor_id = Column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    notes = Column(Text, nullable=True)

    contributor = relationship("User", back_populates="routes")
    waypoints = relationship(
        "Waypoint",
        back_populates="route",
        order_by="Waypoint.sequence_order",
        cascade="all, delete-orphan",
    )
    verifications = relationship("RouteVerification", back_populates="route")


class Waypoint(Base):
    """
    A single stop or zone along a Route, in order.

    This is the KEY table for the routing algorithm.
    Every named road, junction, market, or landmark the vehicle
    passes through is stored here — not just the final stop.
    The origin is always sequence 0 and the destination the last
    sequence; the backend guarantees this when a route is created.

    `name` is the name the contributor used for this stop on this route
    (what the conductor hint says). `location_id` ties it to the shared
    physical place.

    Why this matters:
    - Case 3 (mid-route drop) works because we can match a user's
      destination against waypoints, not just route endpoints.
    - A zone has a radius — if your destination is within that radius
      of a waypoint, we tell you "drop here, walk Xm".
    """
    __tablename__ = "waypoints"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    route_id = Column(UUID(as_uuid=True), ForeignKey("routes.id", ondelete="CASCADE"), nullable=False, index=True)
    location_id = Column(UUID(as_uuid=True), ForeignKey("locations.id", ondelete="SET NULL"), nullable=True, index=True)

    name = Column(String(255), nullable=False)              # e.g. "CMD Road junction"
    sequence_order = Column(Integer, nullable=False)         # 0 = origin, N = destination

    # PostGIS point — the physical location of this stop/zone
    geom = Column(Geometry("POINT", srid=4326), nullable=False)

    # A waypoint can be a precise stop OR a fuzzy zone
    # Zone radius tells the app "you can drop anywhere within Xm of this point"
    is_drop_zone = Column(Boolean, default=False, nullable=False)
    zone_radius_m = Column(Integer, default=100, nullable=True)  # only relevant if is_drop_zone

    # Is this a known boarding point? (bus stop, keke park, etc.)
    is_boarding_point = Column(Boolean, default=False, nullable=False)

    landmark_hint = Column(String(255), nullable=True)  # e.g. "near Access Bank"

    route = relationship("Route", back_populates="waypoints")
    location = relationship("Location", back_populates="waypoints")


class RouteVerification(Base):
    """
    When a user confirms a route is accurate.
    Once a route hits 3 verifications it becomes 'active'.
    Once it hits 3 reports it gets 'flagged' for review.
    """
    __tablename__ = "route_verifications"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    route_id = Column(UUID(as_uuid=True), ForeignKey("routes.id", ondelete="CASCADE"), nullable=False, index=True)
    user_id = Column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    is_report = Column(Boolean, default=False, nullable=False)  # True = reporting problem
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    note = Column(Text, nullable=True)

    route = relationship("Route", back_populates="verifications")
    user = relationship("User", back_populates="verifications")