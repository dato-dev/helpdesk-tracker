from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from app.core.config import settings
from app.api.v1 import auth, users, categories, sla, tickets
from app.api.v1 import statuses, comments, history, notifications, user_roles

app = FastAPI(title="HelpDesk API", version="0.1.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=[o.strip() for o in settings.CORS_ALLOW_ORIGINS.split(",")] if settings.CORS_ALLOW_ORIGINS else ["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth.router, prefix="/api/v1/auth", tags=["auth"])
app.include_router(users.router, prefix="/api/v1/users", tags=["users"])
app.include_router(categories.router, prefix="/api/v1/categories", tags=["categories"])
app.include_router(sla.router, prefix="/api/v1/sla-policies", tags=["sla"])
app.include_router(tickets.router, prefix="/api/v1/tickets", tags=["tickets"])
app.include_router(statuses.router,      prefix="/api/v1/statuses",       tags=["statuses"])
app.include_router(comments.router,      prefix="/api/v1",                tags=["comments"])
app.include_router(history.router,       prefix="/api/v1",                tags=["history"])
app.include_router(notifications.router, prefix="/api/v1/notifications",  tags=["notifications"])
app.include_router(user_roles.router,    prefix="/api/v1",                tags=["user-roles"])

@app.get("/health")
def health():
    return {"status": "ok"}
