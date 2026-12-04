from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from app.routers import journey, routes, users, auth, locations
from app.config import get_settings

settings = get_settings()
 
app = FastAPI(
    title="TrekkNG API",
    description="Community-powered public transit routing for Nigerian cities",
    version="0.1.0",
    docs_url="/docs",
    redoc_url="/redoc",
)
 
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"] if settings.environment == "development" else ["https://trekkng.app"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


app.include_router(auth.router, prefix="/api/v1")
app.include_router(journey.router, prefix="/api/v1")
app.include_router(routes.router, prefix="/api/v1")
app.include_router(users.router, prefix="/api/v1")
app.include_router(locations.router, prefix="/api/v1")
app.include_router(routes.admin_router, prefix="/api/v1")
 
 
@app.get("/")
async def root():
    return {
        "name": "TrekkNG API",
        "version": "0.1.0",
        "docs": "/docs",
    }
 
 
@app.get("/health")
async def health():
    return {"status": "ok"}
 
