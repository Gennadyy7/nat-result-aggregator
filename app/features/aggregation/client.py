import httpx

from app.core.logging import get_logger

logger = get_logger(__name__)

DOWNLOAD_TIMEOUT_SEC = 60.0


class NATClient:
    async def download_file(self, url: str) -> bytes:
        logger.info(f'Downloading file from NAT: {url}')

        async with httpx.AsyncClient(timeout=DOWNLOAD_TIMEOUT_SEC) as client:
            try:
                response = await client.get(url)
                response.raise_for_status()
                logger.info(f'Downloaded {len(response.content)} bytes from {url}')
                return response.content
            except httpx.HTTPError as e:
                logger.error(f'Failed to download {url}: {e}')
                raise
