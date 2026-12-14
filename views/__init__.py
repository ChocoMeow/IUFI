from discord.ext import commands

class ButtonOnCooldown(commands.CommandError):
    def __init__(self, retry_after: float) -> None:
        self.retry_after = retry_after
        
from .roll import RollView
from .matchgame import MatchGame
from .quiz import QuizView, ResetAttemptView, QUIZ_SETTINGS
from .frame import FrameView
from .photocard import PhotoCardView
from .shop import ShopView
from .trade import TradeView, PotionTradeView
from .confirm import ConfirmView
from .collection import CollectionView
from .cardinfo import CardInfoView
from .help import HelpView
from .debugs import DebugView
from .drop import DropView
from .battlepass import BattlepassView, BattlepassXPDropView
from .musiclearderboard import MusicLeaderboardView
from .wishlist import WishListView
from .multi_id_modal import MultiIDModal
from .quests import QuestsView
from .christmas_drops import HolidayGiftBoxDropView, GiantSnowmanDropView