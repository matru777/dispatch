import logging

from redis.asyncio import Redis
from redis.exceptions import RedisError


logger = logging.getLogger(__name__)
GEO_KEY = "dispatch:{delivery-locations}:geo"
VERSION_KEY = "dispatch:{delivery-locations}:versions"

# Compare decimal BIGINT versions without Lua floating-point rounding.
UPDATE_LOCATION = """
local previous = redis.call('HGET', KEYS[2], ARGV[1])
local version = ARGV[2]
if previous and (#previous > #version or (#previous == #version and previous > version)) then
    return 0
end
redis.call('GEOADD', KEYS[1], ARGV[3], ARGV[4], ARGV[1])
redis.call('HSET', KEYS[2], ARGV[1], version)
return 1
"""


async def index_location(
    redis: Redis | None, partner_id: int, version: int, latitude: float, longitude: float,
) -> bool:
    if redis is None:
        return False
    try:
        return bool(await redis.eval(
            UPDATE_LOCATION, 2, GEO_KEY, VERSION_KEY, str(partner_id), str(version), longitude, latitude,
        ))
    except RedisError as error:
        logger.warning("Delivery GEO update failed (%s)", type(error).__name__)
        return False


async def nearby_ids(
    redis: Redis, latitude: float, longitude: float, radius_km: int,
) -> list[int]:
    members = await redis.geosearch(
        GEO_KEY, longitude=longitude, latitude=latitude, radius=radius_km, unit="km", sort="ASC",
    )
    # Stale or foreign members cannot become database parameters.
    return [
        int(member) for member in members
        if len(member) <= 19 and member.isascii() and member.isdecimal()
        and 0 < int(member) <= 2**63 - 1
    ]
