from __future__ import annotations

import warnings
from pathlib import Path

from core.config import StudioConfig, load_config
from core.crypto import CryptoManager
from core.database import Database
from core.hardware_probe import HardwareReport, evaluate_hardware_capabilities
from core.log_bus import RingBufferLogHandler, setup_logging
from core.notifier import TelegramNotifier
from core.vpn_manager import VpnManager
from engine.account_pool import AccountPool
from engine.audio_ops import AudioOps
from engine.character_vault import CharacterVault
from engine.director_agent import DirectorVideoAgent
from engine.enhancer import VideoEnhancer
from engine.lipsync_ops import LipSyncEngine
from engine.local_api_server import LocalMuseApiServer
from engine.scheduler import JobScheduler
from engine.video_ops import VideoOps
from engine.video_reverse_skill import VideoReverseEngine
from engine.video_skills_hub import VideoSkillsHub
from muse.auth import MuseAuthManager
from muse.client import MuseClient


class StudioContext:
    """Central dependency container wiring all core, hardware probe, muse, and 15-feature engine services."""

    def __init__(self, config_path: str | Path | None = None) -> None:
        warnings.filterwarnings("ignore", message=".*Proactor event loop does not implement add_reader.*")
        self.log_buffer: RingBufferLogHandler = setup_logging()
        self.config: StudioConfig = load_config(config_path)
        self.db = Database(self.config.db_path)
        self.db.init_db()
        self.crypto = CryptoManager(self.config.secret_key_path)
        self.hardware_report: HardwareReport = evaluate_hardware_capabilities(self.config)
        self.vpn = VpnManager(self.config, db=self.db, crypto=self.crypto)
        self.auth = MuseAuthManager(
            self.config,
            db=self.db,
            crypto=self.crypto,
            vpn=self.vpn,
        )
        self.client = MuseClient(
            self.config,
            db=self.db,
            crypto=self.crypto,
            vpn=self.vpn,
            auth=self.auth,
        )
        self.notifier = TelegramNotifier(self.config)
        self.pool = AccountPool(
            self.config,
            db=self.db,
            auth=self.auth,
            client=self.client,
            notifier=self.notifier,
        )
        self.character_vault = CharacterVault(
            self.config,
            db=self.db,
            client=self.client,
        )
        self.audio_ops = AudioOps(self.config)
        self.skills_hub = VideoSkillsHub(self.config.custom_skills_dir)
        self.video_reverse = VideoReverseEngine()
        self.director_agent = DirectorVideoAgent(self.config, skills_hub=self.skills_hub)
        self.enhancer = VideoEnhancer(self.config)
        self.lipsync_ops = LipSyncEngine(self.config)
        self.video_ops = VideoOps(self.config, db=self.db, audio_ops=self.audio_ops)
        self.scheduler = JobScheduler(
            self.config,
            db=self.db,
            vpn=self.vpn,
            auth=self.auth,
            client=self.client,
            pool=self.pool,
            notifier=self.notifier,
            character_vault=self.character_vault,
            video_ops=self.video_ops,
            audio_ops=self.audio_ops,
            lipsync_ops=self.lipsync_ops,
        )
        self.local_api = LocalMuseApiServer(self)

    def refresh_hardware_report(self) -> HardwareReport:
        self.hardware_report = evaluate_hardware_capabilities(self.config)
        return self.hardware_report

    async def startup(self, auto_start_scheduler: bool = False) -> None:
        self.scheduler.recover_inflight_jobs()
        if self.config.vpn.enabled:
            try:
                await self.vpn.start_tunnel()
                if self.vpn.provider != "proxy_only":
                    await self.vpn.ensure_safe_exit()
            except Exception:
                pass
            self.vpn.start_monitor()
        if self.config.muse.local_api_enabled and not self.config.use_mock_muse:
            try:
                await self.local_api.start()
            except Exception:
                pass
        if not self.config.use_mock_muse:
            self.pool.start_keepalive_daemon()
        if auto_start_scheduler:
            self.scheduler.start()

    async def shutdown(self) -> None:
        await self.pool.stop_keepalive_daemon()
        await self.local_api.stop()
        await self.scheduler.stop()
        await self.client.close()
        await self.vpn.shutdown()
        self.db.dispose()
