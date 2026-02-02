"""
Hyperliquid Market Making Bot - ULTRA OPTIMIZED v3.0
=====================================================
High-performance market making for HIP-3 km markets with:

🚀 VOLUME MAXIMIZATION:
- Ultra-tight spreads with dynamic volatility adjustment
- Multi-level grid with aggressive center weighting
- Instant requoting on fills via WebSocket
- Smart inventory-neutral positioning

💰 PNL PROTECTION:
- Avellaneda-Stoikov fair value skewing
- Volatility-adaptive spread widening
- Fast exit on adverse selection
- Anti-averaging protection with dynamic thresholds
- Momentum detection for flash crashes/pumps
"""

import time
import threading
from datetime import datetime
from collections import deque
import json
import math
import eth_account
from hyperliquid.info import Info
from hyperliquid.exchange import Exchange
from hyperliquid.utils import constants
from typing import Optional, Tuple, List
import signal
import sys
import argparse
import os
import psutil
from rich.console import Console, Group
from rich.table import Table
from rich.live import Live
from rich.panel import Panel
from rich.layout import Layout
from rich.text import Text
from rich import box
from rich.align import Align

# =============================================================================
# CONFIGURATION - OPTIMIZED FOR MAX VOLUME & MIN LOSS
# =============================================================================

# --- 1. COMPTE & API ---
AGENT_PRIVATE_KEY = "A"
ACCOUNT_ADDRESS = "B"
BASE_URL = constants.MAINNET_API_URL

SYMBOL = "km:US500"   # Ex: km:US500, km:GOLD, km:BTC

# --- 2. SIZING OPTIMISÉ ---
ORDER_SIZE_USD = 120.0  # Augmenté pour plus de volume par fill
TARGET_LEVERAGE = 25.0

# --- 3. GESTION DU RISQUE ULTRA-SAFE ---
MAX_POSITION_USD = 300.0   # Réduit pour limiter l'exposition max
STOP_LOSS_USD = 0.25       # Stop loss plus serré ($0.25)
QUICK_EXIT_THRESHOLD = 0.08  # Exit rapide à $0.08 de perte
MAX_COST_PER_MILLION = 120.0 # Kill switch plus strict
MIN_FILLS_FOR_KILL_SWITCH = 10

# --- 4. GRID ULTRA-DENSE POUR MAX VOLUME ---
NUM_LEVELS = 7  # Plus de niveaux = plus d'opportunités
LEVEL_TICK_SPACING = 1  # 0.01$ entre les niveaux
# Multiplicateurs pyramidaux: MAX volume au centre, moins aux extrêmes
LEVEL_MULTIPLIERS = [2.0, 1.8, 1.5, 1.2, 0.8, 0.5, 0.3]

# --- 5. SPREAD & SKEW INTELLIGENT ---
MIN_SPREAD_TICKS = 1      # Spread minimal ultra-serré (0.01$)
BASE_SPREAD_TICKS = 2     # Spread de base (0.02$)
MAX_SPREAD_TICKS = 6      # Spread max en haute volatilité (0.06$)
POSITION_SKEW_FACTOR = 0.25  # Skew agressif pour réduire l'inventaire vite
INVENTORY_TARGET = 0.0    # Position cible = flat
GAMMA = 0.5  # Paramètre Avellaneda-Stoikov (risk aversion)

# --- 6. DÉTECTION DE MOMENTUM ---
MOMENTUM_THRESHOLD = 0.00025  # 0.025% pour détecter les mouvements rapides
VOLATILITY_WINDOW = 30  # Fenêtre de calcul de volatilité (ticks)

# --- 7. MODE HAUTE VITESSE ---
US_MARKET_MODE = True
BATCH_UPDATE_ONLY = True

# --- 8. VITESSES DE REFRESH ---
REFRESH_SPEED_FAST = 0.05   # 50ms pour les urgences
REFRESH_SPEED_NORMAL = 0.15 # 150ms normal (très rapide)
REFRESH_SPEED_SLOW = 0.5    # 500ms quand calme

# --- 9. PARAMÈTRES AVANCÉS ---
REQUOTE_ON_FILL = True      # Requote instantané après chaque fill
SMART_SPREAD_ENABLED = True # Ajuste le spread selon la volatilité
ANTI_ADVERSE_SELECTION = True  # Protection contre les pertes systématiques
FILL_RATE_TARGET = 0.4  # Cible 40% des ordres remplis (ajuste spread si trop/pas assez)

# =============================================================================
# MARKET MAKER CLASS - ULTRA OPTIMIZED
# =============================================================================

class MarketMaker:
    def __init__(self):
        self.wallet = eth_account.Account.from_key(AGENT_PRIVATE_KEY)
        self.info = Info(BASE_URL, skip_ws=True, perp_dexs=["km"])
        self.exchange = Exchange(
            self.wallet, 
            base_url=BASE_URL, 
            account_address=ACCOUNT_ADDRESS, 
            perp_dexs=["km"]
        )
        
        # WebSocket State
        self.ws_info = None
        self.latest_bbo = None
        self.latest_position = 0.0
        self.latest_unrealized_pnl = 0.0
        self.ws_ready = False
        
        self.running = True
        self.buy_oids: list[int] = []
        self.sell_oids: list[int] = []
        
        # State tracking for Smart Refresh
        self.last_bbo = None
        self.last_position = None
        self.last_mid_price = None
        self.last_equity = 0.0
        
        # === NEW: Advanced Tracking ===
        self.price_history: deque = deque(maxlen=VOLATILITY_WINDOW)
        self.fill_history: deque = deque(maxlen=100)  # Track recent fills for fill rate
        self.order_place_times: dict = {}  # Track when orders were placed
        self.volatility = 0.0
        self.realized_spread = 0.0
        self.fill_rate = 0.0
        self.adverse_selection_score = 0.0
        self.last_fill_time = 0
        self.consecutive_losses = 0
        self.best_pnl_session = 0.0
        
        # Load Configuration
        self.load_config()
        
    def load_config(self):
        """Load configuration from global constants"""
        self.strategy_name = "MM ULTRA v3.0 ⚡"
        self.strategy_desc = f"Levier: {TARGET_LEVERAGE}x | Grid: {NUM_LEVELS} lvls | Smart Spread"
        
        # Refresh settings
        self.BASE_REFRESH_INTERVAL = REFRESH_SPEED_NORMAL
        self.URGENT_REFRESH_INTERVAL = REFRESH_SPEED_FAST
        self.MAX_REFRESH_INTERVAL = REFRESH_SPEED_SLOW
        self.MOVEMENT_THRESHOLD = 0.00012  # Ultra sensitive
        self.current_refresh_interval = self.BASE_REFRESH_INTERVAL
        
        # MM parameters
        self.NUM_LEVELS = NUM_LEVELS
        self.LEVEL_TICK_SPACING = LEVEL_TICK_SPACING
        self.LEVEL_MULTIPLIERS = LEVEL_MULTIPLIERS
        self.STOP_LOSS_THRESHOLD = STOP_LOSS_USD
        self.POSITION_SKEW_FACTOR = POSITION_SKEW_FACTOR
        self.MIN_SPREAD_TICKS = MIN_SPREAD_TICKS
        
        # Dynamic spread state
        self.current_spread_ticks = BASE_SPREAD_TICKS
        
        # Stats tracking
        self.hourly_volume_history = []
        self.target_leverage = TARGET_LEVERAGE
        
        # Stats tracking
        self.total_volume = 0.0
        self.total_fees = 0.0
        self.session_pnl = 0.0
        self.fills_count = 0
        self.processed_fill_ids = set()
        
        # Real-time WebSocket State
        self.ws_ready = False
        self.latest_bbo = None
        self.latest_position = 0.0
        self.latest_unrealized_pnl = 0.0
        self.ws_equity = 0.0
        self.open_oids_state = set()
        self.console = Console()
        self.start_time = time.time()
        self.last_status = "Initializing..."
        self.current_spread = 0.0
        
        # Real-time Event Event
        self.feed_event = threading.Event()
        self.last_sync_time = 0
        self.orders_need_sync = False
        
        # Setup graceful shutdown
        signal.signal(signal.SIGINT, self._shutdown)
        signal.signal(signal.SIGTERM, self._shutdown)

        if US_MARKET_MODE:
            self._start_websocket()
    
    def _start_websocket(self):
        """Initialize WebSocket connection for real-time updates"""
        self.console.print("[bold magenta]⚡ Starting High-Speed WebSocket Feed...[/]")
        self.ws_info = Info(BASE_URL, skip_ws=False, perp_dexs=["km"])
        
        # Subscribe to L2 Book for BBO
        self.ws_info.subscribe({"type": "l2Book", "coin": SYMBOL}, self._handle_l2_update)
        # Subscribe to User events for fills/position
        self.ws_info.subscribe({"type": "userEvents", "user": ACCOUNT_ADDRESS}, self._handle_user_update)
        
        self.ws_ready = True

    def _handle_l2_update(self, data):
        """Callback for L2 Book updates with volatility tracking"""
        try:
            # Handle both 'data' wrapper and direct payload
            payload = data.get("data", data)
            levels = payload.get("levels", [])
            if len(levels) >= 2:
                # Levels structure: [[{'px': 'px', 'sz': 'sz'}, ...], [...]]
                best_bid = float(levels[0][0]["px"])
                best_ask = float(levels[1][0]["px"])
                mid = (best_bid + best_ask) / 2
                self.latest_bbo = (best_bid, best_ask, mid)
                if not self.ws_ready: self.ws_ready = True
                
                # === VOLATILITY TRACKING ===
                self.price_history.append((time.time(), mid))
                if len(self.price_history) >= 5:
                    self._update_volatility()
                
                # Signal the main loop immediately!
                self.feed_event.set()
        except Exception as e:
            pass
    
    def _update_volatility(self):
        """Calculate rolling volatility from price history"""
        if len(self.price_history) < 5:
            return
        
        prices = [p[1] for p in self.price_history]
        returns = [(prices[i] - prices[i-1]) / prices[i-1] for i in range(1, len(prices))]
        
        if returns:
            # Standard deviation of returns (annualized factor not needed for relative comparison)
            mean_return = sum(returns) / len(returns)
            variance = sum((r - mean_return) ** 2 for r in returns) / len(returns)
            self.volatility = math.sqrt(variance) * 100  # As percentage
    
    def _calculate_adaptive_spread(self) -> int:
        """
        Calculate spread based on volatility, fill rate, and adverse selection
        Returns spread in ticks
        """
        if not SMART_SPREAD_ENABLED:
            return BASE_SPREAD_TICKS
        
        base = BASE_SPREAD_TICKS
        
        # 1. Volatility adjustment: higher vol = wider spread
        if self.volatility > 0.05:  # High volatility
            base = min(base + 2, MAX_SPREAD_TICKS)
        elif self.volatility > 0.02:  # Medium volatility
            base = min(base + 1, MAX_SPREAD_TICKS)
        elif self.volatility < 0.01:  # Low volatility - tighten spread
            base = max(base - 1, MIN_SPREAD_TICKS)
        
        # 2. Fill rate adjustment
        if self.fills_count > 10:
            elapsed = max(time.time() - self.start_time, 60)
            fills_per_min = self.fills_count / (elapsed / 60)
            
            if fills_per_min > 5:  # Too many fills = probably giving edge
                base = min(base + 1, MAX_SPREAD_TICKS)
            elif fills_per_min < 1:  # Not enough fills = tighten
                base = max(base - 1, MIN_SPREAD_TICKS)
        
        # 3. Adverse selection: if losing money, widen spread
        if self.session_pnl < -0.5 and self.fills_count > 5:
            base = min(base + 2, MAX_SPREAD_TICKS)
        
        # 4. Consecutive losses protection
        if self.consecutive_losses >= 3:
            base = min(base + 1, MAX_SPREAD_TICKS)
        
        return base

    def _handle_user_update(self, data):
        """Callback for User events - Full State Tracking with PnL Analysis"""
        try:
            payload = data.get("data", {})
            
            # Update Position from UserState if provided
            if "clearinghouseState" in payload:
                ch = payload["clearinghouseState"]
                for entry in ch.get("assetPositions", []):
                    pos = entry.get("position", {})
                    if pos.get("coin") == SYMBOL or SYMBOL.endswith(pos.get("coin", "")):
                        self.latest_position = float(pos.get("szi", 0))
                        self.latest_unrealized_pnl = float(pos.get("unrealizedPnl", 0))
                
                margin = ch.get("marginSummary", {})
                self.ws_equity = float(margin.get("accountValue", 0))

            # Update Fills & Volume with Advanced Tracking
            if "fills" in payload:
                for fill in payload["fills"]:
                    if fill.get("coin") == SYMBOL or SYMBOL.endswith(fill.get("coin", "")):
                        tid = str(fill.get("tid"))
                        oid = int(fill.get("oid", 0))
                        
                        if tid not in self.processed_fill_ids:
                            self.processed_fill_ids.add(tid)
                            px, sz = float(fill["px"]), float(fill["sz"])
                            fee = float(fill.get("fee", 0))
                            closed_pnl = float(fill.get("closedPnl", 0))
                            
                            self.total_volume += px * sz
                            self.fills_count += 1
                            self.total_fees += fee
                            self.session_pnl += closed_pnl
                            
                            # === ADVANCED: Track fill for analysis ===
                            self.fill_history.append({
                                'time': time.time(),
                                'price': px,
                                'size': sz,
                                'pnl': closed_pnl,
                                'oid': oid
                            })
                            self.last_fill_time = time.time()
                            
                            # Track consecutive losses
                            if closed_pnl < -0.01:
                                self.consecutive_losses += 1
                            else:
                                self.consecutive_losses = 0
                            
                            # Track best PnL
                            self.best_pnl_session = max(self.best_pnl_session, self.session_pnl)
                            
                            # Remove from local tracked orders
                            if oid in self.buy_oids:
                                self.buy_oids.remove(oid)
                            if oid in self.sell_oids:
                                self.sell_oids.remove(oid)
                            
                            # === INSTANT REQUOTE on fill ===
                            if REQUOTE_ON_FILL:
                                self.orders_need_sync = True
                                self.feed_event.set()
            
            self.ws_ready = True
        except Exception:
            pass
    
    def _shutdown(self, signum, frame):
        """Graceful shutdown - cancel all orders and close positions"""
        self.emergency_full_stop(reason="Signal/Ctrl+C")

    def emergency_full_stop(self, reason: str = "Unknown"):
        """
        ROBUST SHUTDOWN PROCEDURE
        1. Cancel tracked orders
        2. Scan API for orphan orders
        3. Close position via API state with VERIFICATION LOOP
        """
        print(f"\n⚠️  INITIATING EMERGENCY STOP: {reason}")
        self.running = False
        
        # 1. Cancel all pending orders (Tracked ones first)
        self.cancel_all_orders()
        
        # 1.5. FORCE Cancel all open orders via API (To catch ghosts/limit orders)
        print("🔍 Scanning for remaining open orders on API...")
        self.cancel_all_open_orders_via_api()

        # 2. Securely close position with RETRIES
        print("Checking final position via API...")
        
        max_retries = 10  # Try for 10 times to ensure close
        for i in range(max_retries):
            # Fetch position directly to handle errors explicitly
            current_pos = 0.0
            fetch_success = False
            
            try:
                user_state = self.info.user_state(ACCOUNT_ADDRESS, dex="km")
                if "assetPositions" in user_state:
                    for pos in user_state["assetPositions"]:
                        coin = pos.get("position", {}).get("coin", "")
                        if coin == SYMBOL or SYMBOL.endswith(coin):
                            current_pos = float(pos["position"].get("szi", 0))
                            break
                fetch_success = True
            except Exception as e:
                print(f"⚠️ Failed to fetch position (Attempt {i+1}): {e}")
                time.sleep(0.5)
                # If we can't fetch, we can't be sure, but we might try blindly closing if we had a last known position?
                # For now, just continue and retry fetch
                continue 
            
            # Check if closed
            if fetch_success and abs(current_pos) < 0.0001:
                print(f"✅ Position is safely closed: {current_pos} {SYMBOL}")
                break
            
            if fetch_success:
                print(f"🚨 Closing remaining position: {current_pos} {SYMBOL} (Attempt {i+1}/{max_retries})")
                # CALL CLOSE
                self.close_position(known_position=current_pos)
            
            # Wait a bit for fill and propagation
            print("⏳ Waiting for fill...")
            time.sleep(1.5)
            
        print("✅ Shutdown sequence complete. Goodbye!")
        sys.exit(0)

    def cancel_all_open_orders_via_api(self):
        """Fetch ALL open orders from API and cancel the ones for our symbol"""
        try:
            open_orders = self.info.open_orders(ACCOUNT_ADDRESS)
            target_base = SYMBOL.split(':')[-1] # "US500"
            
            count = 0
            for order in open_orders:
                # Check if order belongs to our symbol (handle "km:US500" vs "US500")
                o_coin = order.get("coin", "")
                if o_coin == SYMBOL or o_coin == target_base:
                    oid = order.get("oid")
                    print(f"Cancelling orphan order {oid} ({o_coin})...")
                    self.exchange.cancel(o_coin, oid)
                    count += 1
            
            if count > 0:
                print(f"✅ Cancelled {count} orphan orders via API.")
            else:
                print("✅ No orphan orders found on API.")
                
        except Exception as e:
            print(f"⚠️ Failed to fetch/cancel API orders: {e}")
    
    def get_bbo(self) -> Optional[tuple[float, float, float]]:
        """Fetch current best bid, best ask, and mid price from order book"""
        try:
            # Get L2 order book
            book = self.info.l2_snapshot(SYMBOL)
            if book and "levels" in book:
                bids = book["levels"][0]  # [[price, size], ...]
                asks = book["levels"][1]
                
                if bids and asks:
                    best_bid = float(bids[0]["px"])
                    best_ask = float(asks[0]["px"])
                    mid = (best_bid + best_ask) / 2
                    return (best_bid, best_ask, mid)
        except Exception as e:
            pass  # Silent error for dashboard
        return None
    
    def get_position_and_pnl(self) -> tuple[float, float]:
        """Get current position size and unrealized PNL for the symbol"""
        try:
            user_state = self.info.user_state(ACCOUNT_ADDRESS)
            target_base = SYMBOL.split(':')[-1] # "US500"
            
            if "assetPositions" in user_state:
                for pos in user_state["assetPositions"]:
                    p_coin = pos.get("position", {}).get("coin", "")
                    if p_coin == SYMBOL or p_coin == target_base:
                        size = float(pos["position"].get("szi", 0))
                        unrealized_pnl = float(pos["position"].get("unrealizedPnl", 0))
                        return (size, unrealized_pnl)
        except Exception:
            pass
        return (0.0, 0.0)
    
    def get_account_info(self) -> tuple[float, float, float]:
        """Get account equity, margin used, and available margin"""
        try:
            user_state = self.info.user_state(ACCOUNT_ADDRESS)
            
            # 1. Check Perps/Broker balance
            margin = (
                user_state.get("marginSummary") or 
                user_state.get("crossMarginSummary") or
                user_state.get("clearinghouseState", {}).get("marginSummary")
            )
            
            if margin and float(margin.get("accountValue", 0)) > 0:
                equity = float(margin.get("accountValue", 0))
                margin_used = float(margin.get("totalMarginUsed", 0))
                available = equity - margin_used
                return (equity, margin_used, available)
            
            # 2. Check Spot balance (common mistake: money not transferred)
            spot_state = self.info.spot_user_state(ACCOUNT_ADDRESS)
            spot_balances = spot_state.get("balances", [])
            total_spot = sum(float(b.get("total", 0)) for b in spot_balances if b.get("coin") == "USDC")
            
            if total_spot > 0:
                self.last_status = f"⚠️ Money is in SPOT (${total_spot:.1f}). Transfer to Perps!"
                return (0.0, 0.0, 0.0)
                
            self.last_status = "⚠️ Wallet $0.00 (Check Master Address)"
        except Exception as e:
            self.last_status = f"❌ Account Error: {str(e)[:20]}"
        return (0.0, 0.0, 0.0)
    
    def fetch_and_update_fills(self):
        """Fetch recent fills from API and update volume/fees/PNL stats"""
        try:
            fills = self.info.user_fills(ACCOUNT_ADDRESS)
            target_base = SYMBOL.split(':')[-1] # "US500"
            
            for fill in fills:
                # Normalize coin name
                f_coin = fill.get("coin", "")
                if f_coin != SYMBOL and f_coin != target_base:
                    continue
                    
                fill_time = fill.get("time", 0)
                if fill_time < self.session_start_timestamp:
                    continue
                
                # Create unique fill ID using tid (transaction ID)
                fill_id = str(fill.get("tid", ""))
                
                if fill_id in self.processed_fill_ids:
                    continue
                
                # Process this fill
                self.processed_fill_ids.add(fill_id)
                
                # Extract fill data
                price = float(fill.get("px", 0))
                size = float(fill.get("sz", 0))
                fee = float(fill.get("fee", 0))
                closed_pnl = float(fill.get("closedPnl", 0))
                
                # Update stats
                trade_value = price * size
                self.total_volume += trade_value
                self.total_fees += abs(fee)
                self.session_pnl += closed_pnl
                self.fills_count += 1
                
                # Update status with last fill
                direction = fill.get("dir", "")
                if "Long" in direction:
                    self.last_status = f"🟢 FILL: {size} @ ${price:.2f}"
                else:
                    self.last_status = f"🔴 FILL: {size} @ ${price:.2f}"
                
        except Exception as e:
            pass  # Silent error for dashboard
    
    def get_position(self) -> float:
        """Get current position size for the symbol"""
        try:
            user_state = self.info.user_state(ACCOUNT_ADDRESS)
            if "assetPositions" in user_state:
                for pos in user_state["assetPositions"]:
                    coin = pos.get("position", {}).get("coin", "")
                    if coin == SYMBOL or SYMBOL.endswith(coin):
                        return float(pos["position"].get("szi", 0))
        except Exception as e:
            pass
        return 0.0
        
    def calculate_dynamic_size(self, mid_price: float) -> float:
        """Calculate base order size based on equity and target leverage"""
        if mid_price == 0:
            return 0.01

        # 1. FIXED SIZE (Si configuré)
        if ORDER_SIZE_USD > 0:
            return round(ORDER_SIZE_USD / mid_price, 5)

        # 2. DYNAMIC SIZE (Automatique)
        equity, margin_used, available = self.get_account_info()
        
        # Defensive fallback
        if equity <= 0:
            equity = 10.0 # Maintain minimal assumption if API fails
            
        # Total Notional we want to deploy = Equity * Target Leverage
        # We use a 99% buffer to MAXIMIZE usage (Full Send Mode)
        target_total_notional = equity * self.target_leverage * 0.99
        
        # Save for dashboard
        self.last_equity = equity
        
        # Calculate sum of multipliers to split the notional
        # We assume we might be filled on one full side (e.g. all bids)
        sum_multipliers = sum(self.LEVEL_MULTIPLIERS)
        
        # Base Notional (for multiplier 1.0)
        base_notional = target_total_notional / sum_multipliers
        
        # Convert to units
        base_size = base_notional / mid_price
        
        # Enforce minimum size (approx $10 usually, strictly 0.0001 or similar)
        # Hyperliquid min size varies, usually ~$10
        min_size = 12.0 / mid_price
        
        return max(round(base_size, 5), round(min_size, 5))

    def calculate_levels(self, best_bid: float, best_ask: float, position: float) -> tuple[list[tuple[float, float]], list[tuple[float, float]]]:
        """
        ULTRA-OPTIMIZED Level Calculation with Avellaneda-Stoikov Model
        
        Objectifs:
        1. MAX VOLUME: Spreads serrés, beaucoup de niveaux
        2. MIN LOSS: Skew intelligent basé sur l'inventaire
        3. ADAPTATIF: Spread dynamique selon volatilité
        """
        tick = 0.01
        mid_price = (best_bid + best_ask) / 2
        
        # === 1. DYNAMIC SPREAD CALCULATION ===
        adaptive_spread_ticks = self._calculate_adaptive_spread()
        self.current_spread_ticks = adaptive_spread_ticks
        
        # === 2. AVELLANEDA-STOIKOV FAIR PRICE ===
        # Formule: Fair = Mid - q * gamma * sigma^2 * T
        # Simplifié pour HFT: Fair = Mid - position * skew_factor
        
        # Skew plus agressif quand position est grande
        position_normalized = position * mid_price / 100  # Normaliser en $ centaines
        inventory_skew = position_normalized * self.POSITION_SKEW_FACTOR
        
        # Ajouter un terme quadratique pour accélérer le rebalancement des grosses positions
        if abs(position_normalized) > 1:
            inventory_skew += (position_normalized ** 2) * 0.05 * (1 if position > 0 else -1)
        
        fair_price = mid_price - inventory_skew
        
        # === 3. SPREAD OPTIMAL ===
        # Base spread + volatility adjustment
        half_spread = (adaptive_spread_ticks * tick) / 2
        
        # Start prices
        start_bid = fair_price - half_spread
        start_ask = fair_price + half_spread
        
        # === 4. SÉCURITÉ: Anti-crossing ===
        # Ne jamais croiser le spread du marché
        start_bid = min(start_bid, best_bid)
        start_ask = max(start_ask, best_ask)
        
        # Si on risque de cross, on recule
        if start_bid >= start_ask:
            spread_needed = tick * 2
            start_bid = fair_price - spread_needed / 2
            start_ask = fair_price + spread_needed / 2
        
        bids = []
        asks = []
        
        # === 5. GÉNÉRATION DE LA GRILLE PYRAMIDALE ===
        for i in range(self.NUM_LEVELS):
            # Écartement progressif
            level_offset = i * self.LEVEL_TICK_SPACING * tick
            
            # Multiplicateur de taille (pyramidal - plus gros au centre)
            if i < len(self.LEVEL_MULTIPLIERS):
                multiplier = self.LEVEL_MULTIPLIERS[i]
            else:
                multiplier = self.LEVEL_MULTIPLIERS[-1] * 0.5
            
            # === SIZE BOOST basé sur la direction de l'inventaire ===
            # Si on est long, boost les asks pour vendre plus vite
            # Si on est short, boost les bids pour racheter plus vite
            exit_boost = 1.0
            if position > 0.01:  # Long position
                exit_boost = 1.0 + min(abs(position_normalized) * 0.2, 0.5) if i < 2 else 1.0
                # Reduce bid size when long
                bid_size_factor = max(0.3, 1.0 - abs(position_normalized) * 0.15)
                ask_size_factor = exit_boost
            elif position < -0.01:  # Short position
                exit_boost = 1.0 + min(abs(position_normalized) * 0.2, 0.5) if i < 2 else 1.0
                ask_size_factor = max(0.3, 1.0 - abs(position_normalized) * 0.15)
                bid_size_factor = exit_boost
            else:
                bid_size_factor = 1.0
                ask_size_factor = 1.0
            
            # Calcul Taille
            base_size = self.calculate_dynamic_size(mid_price)
            bid_size = round(base_size * multiplier * bid_size_factor, 5)
            ask_size = round(base_size * multiplier * ask_size_factor, 5)
            
            p_bid = round(start_bid - level_offset, 2)
            p_ask = round(start_ask + level_offset, 2)
            
            # Validation: prix positifs et tailles minimales
            if p_bid > 0 and bid_size > 0.001:
                bids.append((p_bid, round(bid_size, 3)))
            if p_ask > 0 and ask_size > 0.001:
                asks.append((p_ask, round(ask_size, 3)))
            
        return bids, asks

    def cancel_all_orders(self):
        """Cancel tracked orders using BULK CANCEL for speed"""
        if not self.buy_oids and not self.sell_oids:
            return []
            
        try:
            all_oids = self.buy_oids + self.sell_oids
            if not all_oids:
                return []

            # Prepare bulk cancel payload
            cancellations = []
            for oid in all_oids:
                cancellations.append({
                    "coin": SYMBOL,
                    "oid": oid
                })
            
            # Execute Bulk Cancel
            # self.exchange.bulk_cancel is faster than loop
            self.exchange.bulk_cancel(cancellations)
            
            # Assume success for local state to unblock immediately
            self.buy_oids = []
            self.sell_oids = []
            self.order_details.clear()
            
            return all_oids
        except Exception as e:
            self.buy_oids = []
            self.sell_oids = []
            return []

    def close_position(self, known_position: Optional[float] = None):
        """Close any open position for the SYMBOL using real-time cached state"""
        try:
            # Use real-time WS state for instant reaction
            position = known_position if known_position is not None else self.latest_position
            if abs(position) < 0.0001:
                return
            
            self.console.print(f"[bold red]💥 MARKET CLOSE: {position} {SYMBOL}[/]")
            
            # Use the simple and robust market_close from the SDK which handles 'km' correctly
            print(f"Attempting Market Close for {SYMBOL}...")
            res = self.exchange.market_close(SYMBOL)
            
            # Check success
            status = res.get("status")
            print(f"Close Result: {status} | {res}")
            
        except Exception as e:
            self.console.print(f"[red]❌ Close Fail: {e}[/]")

    def place_order_batch(self, bids, asks):
        """Place all orders in a single batch request for maximum speed"""
        if not bids and not asks:
            return [], []
            
        order_requests = []
        
        # Build all order requests
        for p, s in bids:
            order_requests.append({
                "name": SYMBOL,
                "is_buy": True,
                "sz": s,
                "limit_px": p,
                "order_type": {"limit": {"tif": "Alo"}},
                "reduce_only": False
            })
            
        for p, s in asks:
            order_requests.append({
                "name": SYMBOL,
                "is_buy": False,
                "sz": s,
                "limit_px": p,
                "order_type": {"limit": {"tif": "Alo"}},
                "reduce_only": False
            })

        if not order_requests:
            return [], []

    def place_order_batch(self, bids, asks):
        """Place all orders in a single batch request for TRUE speed"""
        if not bids and not asks:
            return [], []
            
        order_requests = []
        for p, s in bids:
            order_requests.append({
                "coin": SYMBOL,
                "is_buy": True,
                "sz": s,
                "limit_px": p,
                "order_type": {"limit": {"tif": "Alo"}},
                "reduce_only": False
            })
            
        for p, s in asks:
            order_requests.append({
                "coin": SYMBOL,
                "is_buy": False,
                "sz": s,
                "limit_px": p,
                "order_type": {"limit": {"tif": "Alo"}},
                "reduce_only": False
            })

        try:
            # USE BULK API
            result = self.exchange.bulk_orders(order_requests)
            new_buy_oids = []
            new_sell_oids = []
            
            if result.get("status") == "ok":
                data = result.get("response", {}).get("data", {})
                statuses = data.get("statuses", [])
                for i, st in enumerate(statuses):
                    if "resting" in st:
                        oid = st["resting"]["oid"]
                        if order_requests[i]["is_buy"]: new_buy_oids.append(oid)
                        else: new_sell_oids.append(oid)
            else:
                self.last_status = f"❌ Bulk Error: {str(result.get('response'))[:30]}"
            
            return new_buy_oids, new_sell_oids
        except Exception as e:
            self.last_status = f"❌ Batch Exception"
            return [], []

    def place_order(self, is_buy: bool, price: float, size: float) -> Optional[int]:
        """Place a limit order and return order ID"""
        try:
            result = self.exchange.order(
                name=SYMBOL,
                is_buy=is_buy,
                sz=size,
                limit_px=price,
                order_type={"limit": {"tif": "Alo"}},  # Post-only
                reduce_only=False,
            )
            
            if result.get("status") != "ok":
                err_msg = str(result.get("response", ""))
                self.last_status = f"❌ Order Rejected: {err_msg[:30]}"
                return None

            statuses = result.get("response", {}).get("data", {}).get("statuses", [])
            if not statuses:
                self.last_status = "❌ Empty Response"
                return None

            st = statuses[0]
            if "resting" in st:
                oid = st["resting"]["oid"]
                self.order_details[oid] = {"price": price, "size": size, "is_buy": is_buy}
                return oid
            elif "filled" in st:
                # Order was filled immediately
                filled_info = st["filled"]
                filled_size = float(filled_info.get("totalSz", size))
                filled_price = float(filled_info.get("avgPx", price))
                self.total_volume += filled_price * filled_size
                self.fills_count += 1
                return None
            elif "error" in st:
                self.last_status = f"❌ {st['error'][:30]}"
                return None
                
            return None
        except Exception as e:
            self.last_status = f"❌ Order Error: {str(e)[:20]}"
            return None
    
    def generate_dashboard(self, mid_price: float = 0.0, position: float = 0.0) -> Panel:
        """Generate a live dashboard panel with trading stats - ENHANCED"""
        logo_content = r"""[bold cyan]
██╗  ██╗██╗   ██╗██████╗ ███████╗██████╗ ██╗     ██╗ ██████╗ ██╗   ██╗██╗██████╗ 
██║  ██║╚██╗ ██╔╝██╔══██╗██╔════╝██╔══██╗██║     ██║██╔═══██╗██║   ██║██║██╔══██╗
███████║ ╚████╔╝ ██████╔╝█████╗  ██████╔╝██║     ██║██║   ██║██║   ██║██║██║  ██║
██╔══██║  ╚██╔╝  ██╔═══╝ ██╔══╝  ██╔══██╗██║     ██║██║▄▄ ██║██║   ██║██║██║  ██║
██║  ██║   ██║   ██║     ███████╗██║  ██║███████╗██║╚██████╔╝╚██████╔╝██║██████╔╝
╚═╝  ╚═╝   ╚═╝   ╚═╝     ╚══════╝╚═╝  ╚═╝╚══════╝╚═╝ ╚══▀▀═╝  ╚═════╝ ╚═╝╚═════╝ 

[/bold cyan]"""
        # Main stats table
        table = Table(box=box.ROUNDED, show_header=True, header_style="bold cyan")
        table.add_column("PAIR", style="bold white", justify="left")
        table.add_column("COST/1M", style="dim", justify="center")
        table.add_column("VOLUME", style="green", justify="right")
        table.add_column("FEES", style="yellow", justify="right")
        table.add_column("PNL", justify="right")
        table.add_column("POSITION", justify="center")
        
        # Format PNL with color and appropriate precision
        pnl_color = "green" if self.session_pnl >= 0 else "red"
        if abs(self.session_pnl) < 1:
            pnl_text = f"[{pnl_color}]${self.session_pnl:+.4f}[/{pnl_color}]"
        else:
            pnl_text = f"[{pnl_color}]${self.session_pnl:+.2f}[/{pnl_color}]"
        
        # Calculate Cost Per Million
        net_cost = self.total_fees - self.session_pnl
        if self.total_volume > 0:
            cost_per_m = net_cost / (self.total_volume / 1_000_000)
        else:
            cost_per_m = 0.0
        
        cost_color = "green" if cost_per_m < MAX_COST_PER_MILLION * 0.7 else "yellow" if cost_per_m < MAX_COST_PER_MILLION else "red"
        cost_text = f"[{cost_color}]${cost_per_m:.1f}[/{cost_color}]"
        
        # Position display
        pos_color = "cyan" if abs(position) < 0.01 else ("green" if position > 0 else "red")
        pos_notional = position * mid_price if mid_price > 0 else 0
        pos_text = f"[{pos_color}]{position:.3f} (${pos_notional:.1f})[/{pos_color}]"
        
        # Format fees with appropriate precision
        fees_text = f"${self.total_fees:.4f}" if self.total_fees < 1 else f"${self.total_fees:.2f}"
        
        table.add_row(
            f"🔶 {SYMBOL}",
            cost_text,
            f"${self.total_volume:.2f}",
            fees_text,
            pnl_text,
            pos_text
        )
        
        # Volume Projection
        elapsed_hours = (time.time() - self.start_time) / 3600
        if elapsed_hours > 0:
            current_hourly_rate = self.total_volume / elapsed_hours
        else:
            current_hourly_rate = 0
        
        # Fills per minute
        elapsed_mins = max((time.time() - self.start_time) / 60, 1)
        fills_per_min = self.fills_count / elapsed_mins
        
        # Add enhanced caption
        vol_info = f"Vol/H: [bold yellow]${current_hourly_rate:.0f}[/bold yellow]"
        fill_info = f"Fills/min: [cyan]{fills_per_min:.1f}[/cyan]"
        spread_info = f"Spread: [magenta]{self.current_spread_ticks if hasattr(self, 'current_spread_ticks') else '-'}t[/magenta]"
        vol_indicator = f"σ: [dim]{self.volatility:.3f}%[/dim]"
        
        table.caption = f"\n⏱️  {vol_info} | {fill_info} | {spread_info} | {vol_indicator}"

        # Status info table
        status_table = Table(box=None, show_header=False, padding=(0, 1))
        status_table.add_column("Key", style="dim")
        status_table.add_column("Value", style="bold")
        
        runtime = int(time.time() - self.start_time)
        hours, remainder = divmod(runtime, 3600)
        minutes, seconds = divmod(remainder, 60)
        runtime_str = f"{hours}h {minutes}m {seconds}s" if hours > 0 else f"{minutes}m {seconds}s"
        
        # Launch time
        launch_time = datetime.fromtimestamp(self.start_time).strftime("%H:%M:%S")
        
        n_bids, n_asks = len(self.buy_oids), len(self.sell_oids)
        
        status_table.add_row("Runtime", f"{runtime_str} (started {launch_time})")
        status_table.add_row("PAIR", f"[cyan]{SYMBOL}[/]")
        status_table.add_row("Leverage", f"[yellow]{self.target_leverage}x[/]")
        
        status_table.add_row("Mid Price", f"${mid_price:.2f}" if mid_price > 0 else "---")
        status_table.add_row("Orders", f"[green]{n_bids}B[/] / [red]{n_asks}A[/]")
        status_table.add_row("Fills", f"{self.fills_count} trades | Best PnL: ${self.best_pnl_session:.3f}")
        
        # Unrealized PnL
        unreal_color = "green" if self.latest_unrealized_pnl >= 0 else "red"
        status_table.add_row("Unrealized", f"[{unreal_color}]${self.latest_unrealized_pnl:.4f}[/{unreal_color}]")
        
        status_table.add_row("Status", self.last_status)
        
        # Layout
        layout = Layout()
        layout.split_column(
            Layout(Align.center(table), name="main", size=7),
            Layout(Align.center(status_table), name="status", size=10)
        )
        
        return Panel(
            Group(Align.center(Text.from_markup(logo_content)), layout),
            title=f"[bold cyan]🚀 {self.strategy_name.upper()}[/bold cyan]",
            subtitle=f"[dim]Press Ctrl+C to stop | Refresh: {self.current_refresh_interval*1000:.0f}ms | Mode: {'TURBO' if SMART_SPREAD_ENABLED else 'STD'}[/dim]",
            border_style="cyan",
            padding=(1, 2)
        )
    
    def should_quote_buy(self, position: float, mid_price: float) -> bool:
        """Check if we should place a buy order based on position limits (USD Value)"""
        current_notional = position * mid_price
        return current_notional < MAX_POSITION_USD
    
    def should_quote_sell(self, position: float, mid_price: float) -> bool:
        """Check if we should place a sell order based on position limits (USD Value)"""
        current_notional = position * mid_price
        return current_notional > -MAX_POSITION_USD
    
    def run_iteration(self) -> tuple[float, float]:
        """Run one iteration with ZERO HTTP dependencies - ULTRA OPTIMIZED"""
        # 1. GET PRICE FROM WS
        if not self.latest_bbo:
            self.last_status = "⌛ Waiting for Price Feed..."
            return (0.0, 0.0)
            
        best_bid, best_ask, mid_price = self.latest_bbo
        ws_active = True
        
        # 2. GET STATE FROM WS (No HTTP user_state!)
        position = self.latest_position
        unrealized_pnl = self.latest_unrealized_pnl
        equity = self.ws_equity if self.ws_equity > 0 else 10.0
        
        # Dashboard status
        ws_icon = "⚡" if ws_active else "☁️"

        # === KILL SWITCH: COST PER MILLION ===
        if self.total_volume > 0:
            net_cost = self.total_fees - self.session_pnl
            cost_per_m = net_cost / (self.total_volume / 1_000_000)
            if cost_per_m > MAX_COST_PER_MILLION and self.fills_count > MIN_FILLS_FOR_KILL_SWITCH:
                self.last_status = f"🛑 KILL SWITCH: Cost/1M (${cost_per_m:.0f}) > {MAX_COST_PER_MILLION}"
                self.emergency_full_stop(reason="Cost Limit Exceeded")
                return (mid_price, position)
        
        # === DRAWDOWN PROTECTION ===
        if self.best_pnl_session > 0.5 and self.session_pnl < self.best_pnl_session * 0.3:
            # Lost 70% of best profits
            self.last_status = f"🛑 DRAWDOWN: PnL dropped from ${self.best_pnl_session:.2f}"
            self.emergency_full_stop(reason="Drawdown Protection")
            return (mid_price, position)
        
        # Update spread for dashboard
        spread_bps = (best_ask - best_bid) / mid_price * 10000
        self.current_spread = spread_bps
        
        # === SMART REFRESH LOGIC ===
        price_change_pct = 0.0
        is_significant_move = False
        
        if self.last_mid_price is not None:
            price_change_pct = abs(mid_price - self.last_mid_price) / self.last_mid_price
            is_significant_move = price_change_pct >= self.MOVEMENT_THRESHOLD
            is_momentum_flash = price_change_pct >= MOMENTUM_THRESHOLD
        else:
            is_momentum_flash = False
        
        # Periodic sync (every 20s) - reduced for more accuracy
        if time.time() - self.last_sync_time > 20:
            self.orders_need_sync = True
            self.last_sync_time = time.time()
            
        if self.orders_need_sync:
            orders_balanced = False
            self.orders_need_sync = False
        else:
            orders_balanced = (len(self.buy_oids) == self.NUM_LEVELS and 
                               len(self.sell_oids) == self.NUM_LEVELS)
        
        # === EXIT LOGIC - MULTI-TIER ===
        need_emergency_exit = False
        need_urgent_exit = False
        need_quick_exit = False
        exit_side = None
        
        if abs(position) > 0.001:
            exit_side = "SELL" if position > 0 else "BUY"
            position_notional = abs(position * mid_price)
            
            # TIER 1: Emergency exit - big loss
            if unrealized_pnl < -self.STOP_LOSS_THRESHOLD:
                need_emergency_exit = True
            # TIER 2: Urgent exit - moderate loss or big position
            elif unrealized_pnl < -QUICK_EXIT_THRESHOLD or position_notional > MAX_POSITION_USD * 0.8:
                need_urgent_exit = True
            # TIER 3: Quick exit - small loss, prefer to reduce
            elif unrealized_pnl < -0.03:
                need_quick_exit = True
                self.last_status = f"🔄 Reducing @ ${unrealized_pnl:.3f}"
        
        # Determine refresh strategy
        need_refresh = False
        refresh_reason = ""
        
        if need_emergency_exit:
            need_refresh = True
            refresh_reason = f"🚨 STOP LOSS {exit_side}"
            self.current_refresh_interval = self.URGENT_REFRESH_INTERVAL
        
        elif need_urgent_exit:
            need_refresh = True
            refresh_reason = f"⚠️ URGENT {exit_side}"
            self.current_refresh_interval = self.URGENT_REFRESH_INTERVAL
        
        elif need_quick_exit:
            need_refresh = True
            refresh_reason = f"🔄 Quick reduce"
            self.current_refresh_interval = self.BASE_REFRESH_INTERVAL
        
        elif not orders_balanced:
            need_refresh = True
            refresh_reason = f"↻ Rebalancing"
            self.current_refresh_interval = self.BASE_REFRESH_INTERVAL
        
        elif not self.buy_oids and not self.sell_oids:
            need_refresh = True
            refresh_reason = f"📊 Initial orders"
            self.current_refresh_interval = self.BASE_REFRESH_INTERVAL
        
        elif is_momentum_flash:
            need_refresh = True
            refresh_reason = f"⚡ FLASH {price_change_pct*100:.3f}%"
            self.current_refresh_interval = self.URGENT_REFRESH_INTERVAL
            
        elif is_significant_move:
            need_refresh = True
            refresh_reason = f"📈 Move {price_change_pct*100:.3f}%"
            self.current_refresh_interval = self.BASE_REFRESH_INTERVAL
        
        else:
            # Market stable - let orders rest but don't sleep too long
            self.current_refresh_interval = min(
                self.current_refresh_interval + 0.1,
                self.MAX_REFRESH_INTERVAL
            )
            self.last_status = f"{ws_icon} 💤 Resting @ ${mid_price:.2f} | Vol: {self.volatility:.3f}%"
            self.last_mid_price = mid_price
            return (mid_price, position)
        
        # === UPDATE STATE ===
        self.last_bbo = self.latest_bbo
        self.last_position = position
        self.last_mid_price = mid_price
        
        # === CALCULATE LEVELS ===
        bid_levels, ask_levels = self.calculate_levels(best_bid, best_ask, position)
        
        # === EMERGENCY EXIT: Market close ===
        if need_emergency_exit:
            if exit_side == "SELL":
                ask_levels = [(best_bid - 0.01, abs(position))]  # Aggressive sell
                bid_levels = []
            else:
                bid_levels = [(best_ask + 0.01, abs(position))]  # Aggressive buy
                ask_levels = []
        
        # === MOMENTUM PROTECTION ===
        elif is_momentum_flash:
            if mid_price > self.last_mid_price:
                # PUMP: Pull asks (don't sell into pump)
                ask_levels = ask_levels[:1] if ask_levels else []
                # Widen bids to catch reversal
            else:
                # DUMP: Pull bids (don't buy falling knife)
                bid_levels = bid_levels[:1] if bid_levels else []
        
        elif need_urgent_exit or need_quick_exit:
            # Keep exit side aggressive, reduce entry side
            if exit_side == "SELL":
                # Prioritize asks, minimize bids
                ask_levels = [(best_bid, abs(position))] + ask_levels[:2]
                bid_levels = bid_levels[:1] if not need_urgent_exit else []
            else:
                bid_levels = [(best_ask, abs(position))] + bid_levels[:2]
                ask_levels = ask_levels[:1] if not need_urgent_exit else []
        else:
            # === NORMAL MODE: Check position limits ===
            can_buy = self.should_quote_buy(position, mid_price)
            can_sell = self.should_quote_sell(position, mid_price)
            
            # === ANTI-ADVERSE SELECTION ===
            if ANTI_ADVERSE_SELECTION and unrealized_pnl < -0.02:
                if position > 0.001:
                    can_buy = False  # Long in loss -> stop buying
                    self.last_status = f"🛡️ Anti-Loss: No more bids"
                elif position < -0.001:
                    can_sell = False  # Short in loss -> stop selling
                    self.last_status = f"🛡️ Anti-Loss: No more asks"
            
            if not can_buy: bid_levels = []
            if not can_sell: ask_levels = []

        # === EXECUTE: Cancel & Replace ===
        self.cancel_all_orders()
        self.buy_oids, self.sell_oids = self.place_order_batch(bid_levels, ask_levels)
        
        n_bids = len(self.buy_oids)
        n_asks = len(self.sell_oids)
        spread_info = f"S:{self.current_spread_ticks}t" if hasattr(self, 'current_spread_ticks') else ""
        self.last_status = f"{ws_icon} {refresh_reason} → {n_bids}B/{n_asks}A {spread_info}"
        
        return (mid_price, position)
        
    def run(self):
        """Run the market maker with live dashboard"""
        mid_price = 0.0
        position = 0.0
        
        with Live(self.generate_dashboard(mid_price, position), refresh_per_second=4, console=self.console) as live:
            while self.running:
                try:
                    # WAIT FOR EVENT instead of sleep
                    # giving it a timeout equal to the refresh interval
                    # This enables INSTANT reaction to WS price updates
                    
                    if self.feed_event.wait(timeout=self.current_refresh_interval):
                        self.feed_event.clear()
                    
                    mid_price, position = self.run_iteration()
                    live.update(self.generate_dashboard(mid_price, position))
                    
                except KeyboardInterrupt:
                    break
                except Exception as e:
                    self.last_status = f"❌ Error: {str(e)[:30]}"
                    live.update(self.generate_dashboard(mid_price, position))
                    time.sleep(1.0) # Backoff on error
        
        self.emergency_full_stop(reason="Loop Ended")

# =============================================================================
# MAIN
# =============================================================================

def kill_other_instances():
    """Finds and kills other instances of market_maker.py to prevent duplicates"""
    current_pid = os.getpid()
    script_name = os.path.basename(__file__)
    killed_count = 0
    
    for proc in psutil.process_iter(['pid', 'name', 'cmdline']):
        try:
            # Check if it's a python process
            if proc.info['name'] and 'python' in proc.info['name'].lower():
                cmdline = proc.info['cmdline']
                # Check if it's running our script and is not our current process
                if cmdline and any(script_name in arg for arg in cmdline) and proc.info['pid'] != current_pid:
                    print(f"🗡️ Found existing instance (PID {proc.info['pid']}). Killing it...")
                    p = psutil.Process(proc.info['pid'])
                    p.terminate()
                    # Wait a bit for termination, then force kill if needed
                    try:
                        p.wait(timeout=3)
                    except psutil.TimeoutExpired:
                        p.kill()
                    killed_count += 1
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue
            
    if killed_count > 0:
        print(f"✅ Cleaned up {killed_count} existing instances.")
    else:
        print("✅ No other instances found. Starting fresh.")

if __name__ == "__main__":
    kill_other_instances()
    mm = MarketMaker()
    mm.run()
