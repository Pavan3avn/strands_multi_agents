import asyncio
import json
import os
from typing import Dict, Any, Optional, List
from datetime import datetime, timedelta
import logging

logger = logging.getLogger("CACHE")


class SessionCacheManager:
    """
    Cache manager with session-level isolation
    Prevents cache collisions between different sessions
    """
    
    def __init__(self, cache_dir: str, ttl_seconds: int = 1800):
        self.cache_dir = cache_dir
        self.ttl = ttl_seconds
        
        # In-memory L1 cache: {session_id: {cache_type: data}}
        self._memory_cache: Dict[str, Dict[str, Any]] = {}
        
        # Track inflight operations: {session_id:cache_type: task}
        self._inflight: Dict[str, asyncio.Task] = {}
        
        # Locks per session
        self._locks: Dict[str, asyncio.Lock] = {}
        
        os.makedirs(cache_dir, exist_ok=True)
        logger.info(f"SessionCacheManager initialized at {cache_dir}")
    
    def _get_lock(self, key: str) -> asyncio.Lock:
        """Get or create lock for a key"""
        if key not in self._locks:
            self._locks[key] = asyncio.Lock()
        return self._locks[key]
    
    def _get_cache_key(self, session_id: str, cache_type: str) -> str:
        """Generate namespaced cache key"""
        return f"{session_id}:{cache_type}"
    
    def _get_file_path(self, session_id: str) -> str:
        """Get cache file path for session"""
        return os.path.join(self.cache_dir, f"{session_id}.json")
    
    async def get(
        self,
        session_id: str,
        cache_type: str
    ) -> Optional[Any]:
        """
        Get cached data for a session
        Checks L1 memory cache, then L2 disk cache
        """
        cache_key = self._get_cache_key(session_id, cache_type)
        
        # Check L1 cache
        if session_id in self._memory_cache:
            if cache_type in self._memory_cache[session_id]:
                logger.debug(f"L1 cache hit: {cache_key}")
                return self._memory_cache[session_id][cache_type]
            logger.debug(f"[{session_id}] no cache key found in cache {cache_key}")
        
        # Check L2 cache (disk)
        lock = self._get_lock(f"file:{session_id}")
        async with lock:
            try:
                file_path = self._get_file_path(session_id)
                
                if os.path.exists(file_path):
                    with open(file_path, 'r') as f:
                        disk_cache = json.load(f)
                    
                    if cache_type in disk_cache:
                        data = disk_cache[cache_type]
                        
                        # Check expiry
                        if 'expires_at' in data:
                            expires_at = datetime.fromisoformat(data['expires_at'])
                            if datetime.utcnow() > expires_at:
                                logger.debug(f"Cache expired: {cache_key}")
                                return None
                        
                        # Load into L1
                        if session_id not in self._memory_cache:
                            self._memory_cache[session_id] = {}
                        self._memory_cache[session_id][cache_type] = data['value']
                        
                        logger.debug(f"L2 cache hit: {cache_key}")
                        return data['value']
                    logger.debug(f"[{session_id}] no cache key found in cache {cache_key}")
            except Exception as e:
                logger.error(f"Error reading cache for {cache_key}: {e}")
        
        return None
    
    async def set(
        self,
        session_id: str,
        cache_type: str,
        data: Any,
        ttl: Optional[int] = None
    ):
        """Set cached data for a session"""
        cache_key = self._get_cache_key(session_id, cache_type)
        ttl = ttl or self.ttl
        
        # Update L1 cache
        if session_id not in self._memory_cache:
            self._memory_cache[session_id] = {}
        self._memory_cache[session_id][cache_type] = data
        
        # Update L2 cache (disk)
        lock = self._get_lock(f"file:{session_id}")
        async with lock:
            try:
                file_path = self._get_file_path(session_id)
                
                # Load existing cache
                disk_cache = {}
                if os.path.exists(file_path):
                    with open(file_path, 'r') as f:
                        disk_cache = json.load(f)
                
                # Update cache entry
                disk_cache[cache_type] = {
                    'value': data,
                    'cached_at': datetime.utcnow().isoformat(),
                    'expires_at': (datetime.utcnow() + timedelta(seconds=ttl)).isoformat()
                }
                
                # Write back
                with open(file_path, 'w') as f:
                    json.dump(disk_cache, f, indent=2, default=str)
                
                logger.debug(f"Cached data: {cache_key} (TTL: {ttl}s)")
                
            except Exception as e:
                logger.error(f"Error writing cache for {cache_key}: {e}")
    
    async def delete(self, session_id: str, cache_type: str):
        """Delete specific cache entry"""
        cache_key = self._get_cache_key(session_id, cache_type)
        
        # Remove from L1
        if session_id in self._memory_cache:
            if cache_type in self._memory_cache[session_id]:
                del self._memory_cache[session_id][cache_type]
        
        # Remove from L2
        lock = self._get_lock(f"file:{session_id}")
        async with lock:
            try:
                file_path = self._get_file_path(session_id)
                
                if os.path.exists(file_path):
                    with open(file_path, 'r') as f:
                        disk_cache = json.load(f)
                    
                    if cache_type in disk_cache:
                        del disk_cache[cache_type]
                        
                        with open(file_path, 'w') as f:
                            json.dump(disk_cache, f, indent=2)
                
                logger.debug(f"Deleted cache: {cache_key}")
                
            except Exception as e:
                logger.error(f"Error deleting cache for {cache_key}: {e}")
    
    async def invalidate_session(self, session_id: str):
        """Invalidate all cache for a session"""
        # Remove from L1
        if session_id in self._memory_cache:
            del self._memory_cache[session_id]
        
        # Remove from L2
        lock = self._get_lock(f"file:{session_id}")
        async with lock:
            try:
                file_path = self._get_file_path(session_id)
                
                if os.path.exists(file_path):
                    os.remove(file_path)
                
                logger.info(f"Invalidated all cache for session {session_id}")
                
            except Exception as e:
                logger.error(f"Error invalidating cache for session {session_id}: {e}")
        
        # Cleanup lock
        lock_key = f"file:{session_id}"
        if lock_key in self._locks:
            del self._locks[lock_key]
    
    async def cleanup_stale_entries(self) -> int:
        """Clean up expired cache entries and old cache files"""
        removed_count = 0
        deleted_files = 0
        
        try:
            for filename in os.listdir(self.cache_dir):
                if filename.endswith('.json') and filename != '.gitkeep':
                    file_path = os.path.join(self.cache_dir, filename)
                    session_id = filename[:-5]  # Remove .json
                    
                    lock = self._get_lock(f"file:{session_id}")
                    async with lock:
                        try:
                            with open(file_path, 'r') as f:
                                disk_cache = json.load(f)
                            
                            # Remove expired entries
                            now = datetime.utcnow()
                            expired_keys = []
                            
                            for cache_type, entry in disk_cache.items():
                                if 'expires_at' in entry:
                                    expires_at = datetime.fromisoformat(entry['expires_at'])
                                    if now > expires_at:
                                        expired_keys.append(cache_type)
                            
                            # Remove expired
                            for key in expired_keys:
                                del disk_cache[key]
                                removed_count += 1
                            
                            # Write back or delete file if empty
                            if disk_cache:
                                with open(file_path, 'w') as f:
                                    json.dump(disk_cache, f, indent=2)
                            else:
                                os.remove(file_path)
                                deleted_files += 1
                                logger.debug(f"Deleted empty cache file: {filename}")
                        
                        except Exception as e:
                            logger.error(f"Error cleaning cache file {filename}: {e}")
        
        except Exception as e:
            logger.error(f"Error in cleanup_stale_entries: {e}")
        
        if deleted_files > 0:
            logger.info(f"Deleted {deleted_files} empty cache files")
        
        return removed_count
    
    def track_inflight(self, session_id: str, cache_type: str, task: asyncio.Task):
        """Track an inflight cache operation"""
        key = self._get_cache_key(session_id, cache_type)
        self._inflight[key] = task
    
    def remove_inflight(self, session_id: str, cache_type: str):
        """Remove an inflight cache operation"""
        key = self._get_cache_key(session_id, cache_type)
        if key in self._inflight:
            del self._inflight[key]
    
    async def wait_for_inflight(self, session_id: str, cache_type: str) -> Optional[Any]:
        """Wait for an inflight cache operation to complete"""
        key = self._get_cache_key(session_id, cache_type)
        
        if key in self._inflight:
            logger.debug(f"Waiting for inflight operation: {key}")
            try:
                result = await self._inflight[key]
                return result
            except Exception as e:
                logger.error(f"Inflight operation failed for {key}: {e}")
        
        return None


# Global instance
_cache_manager = None


def get_cache_manager() -> SessionCacheManager:
    """Get or create global cache manager"""
    global _cache_manager
    
    if _cache_manager is None:
        from settings import settings
        cache_dir = os.path.join(settings.data_dir, "cache")
        _cache_manager = SessionCacheManager(
            cache_dir=cache_dir,
            ttl_seconds=settings.cache_ttl
        )
    
    return _cache_manager