import asyncio
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Request

from app.api.auth_dependencies import Actor, require_admin
from app.core.delivery_geo import index_location
from app.core.tracking_pubsub import publish_tracking_change
from app.schemas.delivery_partners import AvailabilityUpdate, LocationUpdate, PartnerCreate, PartnerResponse
from app.schemas.orders import MAX_BIGINT
from app.services import delivery_partners


router = APIRouter(prefix="/delivery-partners")
PartnerId = Annotated[int, Path(gt=0, le=MAX_BIGINT)]


def require_partner(partner):
    if partner is None:
        raise HTTPException(status_code=404, detail="Delivery partner not found")
    return partner


def own_partner(partner_id: PartnerId, actor: Actor) -> int:
    if actor.role != "DELIVERY_PARTNER" or actor.delivery_partner_id != partner_id:
        raise HTTPException(403, "Delivery partner identity does not match this request")
    return actor.delivery_partner_id


OwnPartner = Annotated[int, Depends(own_partner)]


@router.post("", response_model=PartnerResponse, status_code=201, dependencies=[Depends(require_admin)])
async def register_partner(partner: PartnerCreate, request: Request):
    return await delivery_partners.register_partner(request.app.state.db_pool, partner.name)


@router.get("", response_model=list[PartnerResponse], dependencies=[Depends(require_admin)])
async def list_partners(request: Request):
    return await delivery_partners.list_partners(request.app.state.db_pool)


@router.get("/{partner_id}", response_model=PartnerResponse)
async def get_partner(partner_id: PartnerId, request: Request, actor: Actor):
    if actor.role != "ADMIN":
        partner_id = own_partner(partner_id, actor)
    return require_partner(await delivery_partners.get_partner(request.app.state.db_pool, partner_id))


@router.patch("/{partner_id}/availability", response_model=PartnerResponse)
async def set_availability(partner_id: OwnPartner, change: AvailabilityUpdate, request: Request):
    try:
        partner = await delivery_partners.set_availability(
            request.app.state.db_pool, partner_id, change.availability,
        )
    except delivery_partners.PartnerBusyError:
        raise HTTPException(status_code=409, detail="Delivery partner is busy") from None
    return require_partner(partner)


@router.patch("/{partner_id}/location", response_model=PartnerResponse)
async def update_location(partner_id: OwnPartner, location: LocationUpdate, request: Request):
    state = request.app.state
    partner = require_partner(await delivery_partners.update_location(
        state.db_pool, partner_id, location.latitude, location.longitude,
        track=state.delivery_tracking_enabled,
    ))
    # Publish only after the database commits.
    await asyncio.gather(
        index_location(
            state.redis_client, partner_id, partner["location_version"],
            partner["latitude"], partner["longitude"],
        ),
        publish_tracking_change(state.redis_client, partner.get("tracking_order_id")),
    )
    return partner
