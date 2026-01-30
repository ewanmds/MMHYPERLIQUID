"""
Hyperliquid Market Making Bot
=============================
Simple market making algorithm for HIP-3 km markets (US500, GOLD, etc.)

Features:
- Two-sided quoting (bid & ask)
- Inventory management with position limits
- Dynamic spread adjustment based on inventory
- Automatic order refresh
- Risk controls
- Live dashboard with real-time stats
"""

import time
from datetime import datetime
import json
import eth_account
from hyperliquid.info import Info
from hyperliquid.exchange import Exchange
from hyperliquid.utils import constants
from typing import Optional
import signal
import sys
import argparse
from rich.console import Console, Group
from rich.table import Table
from rich.live import Live
from rich.panel import Panel
from rich.layout import Layout
from rich.text import Text
from rich import box
from rich.align import Align

# =============================================================================
# CONFIGURATION
# =============================================================================

# API Configuration
# =============================================================================
# 🔧 PARAMETRES DU BOT (USER CONFIGURATION)
# =============================================================================

# --- 1. COMPTE & API ---
AGENT_PRIVATE_KEY = "A"
ACCOUNT_ADDRESS = "B"
BASE_URL = constants.MAINNET_API_URL

SYMBOL = "km:US500"   # Ex: km:US500, km:GOLD, km:BTC
ORDER_SIZE_USD = 40.0 # Taille de base de l'ordre en dollars (ex: 20$). Mettre 0 pour automatique.
TARGET_LEVERAGE = 25.0

MAX_POSITION_USD = 20.0  # Position maximale autorisée en Dollars (Notional). Ex: 200$

STOP_LOSS_USD = 0.50
MAX_COST_PER_MILLION = 220.0 # Kill bot if cost/1M volume exceeds this
MIN_FILLS_FOR_KILL_SWITCH = 8 # Only kill if we have at least this many trades
NUM_LEVELS = 4
LEVEL_TICK_SPACING = 1
LEVEL_MULTIPLIERS = [1.0, 1.5, 3.0, 4.5]
MOMENTUM_THRESHOLD = 0.0005 # 0.05% movement detection for flash crashes/pumps


# --- 7. AVANCÉ (ADVANCED) ---
REFRESH_SPEED_FAST = 0.5   # Vitesse de rafraîchissement en cas d'urgence (sec)
REFRESH_SPEED_NORMAL = 1.0 # Vitesse de rafraîchissement normale (sec)
REFRESH_SPEED_SLOW = 3.0   # Vitesse quand le marché est calme (sec)

# =============================================================================
# MARKET MAKER CLASS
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
        
        self.running = True
        self.buy_oids: list[int] = []
        self.sell_oids: list[int] = []
        
        # State tracking for Smart Refresh
        self.last_bbo = None
        self.last_position = None
        self.last_mid_price = None
        self.last_equity = 0.0
        
        # Load Configuration
        self.load_config()
        
    def load_config(self):
        """Load configuration from global constants"""
        self.strategy_name = "Market Making Bot"
        self.strategy_desc = f"Levier: {TARGET_LEVERAGE}x | Grid: {NUM_LEVELS} lvls"
        
        # Refresh settings
        self.BASE_REFRESH_INTERVAL = REFRESH_SPEED_NORMAL
        self.URGENT_REFRESH_INTERVAL = REFRESH_SPEED_FAST
        self.MAX_REFRESH_INTERVAL = REFRESH_SPEED_SLOW
        self.MOVEMENT_THRESHOLD = 0.0003
        self.current_refresh_interval = self.BASE_REFRESH_INTERVAL
        
        # MM parameters
        self.NUM_LEVELS = NUM_LEVELS
        self.LEVEL_TICK_SPACING = LEVEL_TICK_SPACING
        self.LEVEL_MULTIPLIERS = LEVEL_MULTIPLIERS
        self.STOP_LOSS_THRESHOLD = STOP_LOSS_USD
        self.MAX_SKEW_TICKS = 3
        
        # Stats tracking
        self.hourly_volume_history = []
        self.target_leverage = TARGET_LEVERAGE
        
        # Dashboard Stats
        self.console = Console()
        self.total_volume = 0.0
        self.total_fees = 0.0
        self.session_pnl = 0.0
        self.current_spread = 0.0
        self.start_time = time.time()
        self.session_start_timestamp = int(time.time() * 1000)
        self.last_status = "Initializing..."
        self.fills_count = 0
        self.processed_fill_ids = set()
        
        # Order tracking for passive fills detection
        # Maps oid -> {"price": float, "size": float, "is_buy": bool}
        self.order_details: dict[int, dict] = {}
        
        # Setup graceful shutdown
        signal.signal(signal.SIGINT, self._shutdown)
        signal.signal(signal.SIGTERM, self._shutdown)
    
    def _shutdown(self, signum, frame):
        """Graceful shutdown - cancel all orders"""
        print("\n⚠️  Shutting down...")
        self.running = False
        self.cancel_all_orders()
        print("✅ All orders cancelled. Goodbye!")
        sys.exit(0)
    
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
        Calculate bid and ask levels - Tread.fi style with fixed tick spacing
        """
        tick = 0.01
        bids = []
        asks = []
        
        # Start at best bid/ask
        start_bid = best_bid
        start_ask = best_ask
        
        # Light skew based on position
        skew_ticks = 0
        if abs(position) > 0.10:
            skew_ticks = min(int(abs(position) * 3), self.MAX_SKEW_TICKS)
        
        if position > 0:
            start_bid -= (skew_ticks * tick)
        elif position < 0:
            start_ask += (skew_ticks * tick)
            
        # Generate Ladder
        for i in range(self.NUM_LEVELS):
            level_offset = i * self.LEVEL_TICK_SPACING * tick
            
            if i < len(self.LEVEL_MULTIPLIERS):
                multiplier = self.LEVEL_MULTIPLIERS[i]
            else:
                multiplier = self.LEVEL_MULTIPLIERS[-1]
            
            # 💰 Calculate size: Dynamic or Fixed
            base_size = self.calculate_dynamic_size((best_bid + best_ask) / 2)
            level_size = round(base_size * multiplier, 5)
            
            p_bid = round(start_bid - level_offset, 2)
            p_ask = round(start_ask + level_offset, 2)
            
            if p_bid > 0:
                bids.append((p_bid, round(level_size, 3)))
            if p_ask > 0:
                asks.append((p_ask, round(level_size, 3)))
            
        return bids, asks

    def cancel_all_orders(self):
        """Cancel tracked orders and detect passive fills"""
        if not self.buy_oids and not self.sell_oids:
            return []
            
        results = []
        try:
            all_oids = self.buy_oids + self.sell_oids
            for oid in all_oids:
                res = self.exchange.cancel(SYMBOL, oid)
                results.append(res)
                
                # Check if cancel failed because order was already filled
                if res.get("status") == "err":
                    error_msg = str(res.get("response", ""))
                    # If order not found, it was likely filled
                    if "not found" in error_msg.lower() or "unknown" in error_msg.lower():
                        # Order was filled! Track it
                        if oid in self.order_details:
                            details = self.order_details[oid]
                            trade_value = details["price"] * details["size"]
                            self.total_volume += trade_value
                            self.fills_count += 1
                            # Maker fee is typically -0.02% (rebate) but use 0 to be conservative
                            self.total_fees += 0
                            del self.order_details[oid]
                
            # Clean up order details for cancelled orders
            for oid in all_oids:
                if oid in self.order_details:
                    del self.order_details[oid]
                    
            self.buy_oids = []
            self.sell_oids = []
            return results
        except Exception as e:
            self.buy_oids = []
            self.sell_oids = []
            self.order_details.clear()
            return None

    def place_order_batch(self, bids, asks):
        """Place orders (could be optimized to batch, but doing sequential for simplicity)"""
        # Note: Hyperliquid supports batch orders. For 11s interval, sequential is fine.
        new_buy_oids = []
        new_sell_oids = []
        
        for p, s in bids:
            oid = self.place_order(True, p, s)
            if oid: new_buy_oids.append(oid)
            
        for p, s in asks:
            oid = self.place_order(False, p, s)
            if oid: new_sell_oids.append(oid)
            
        return new_buy_oids, new_sell_oids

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
        """Generate a live dashboard panel with trading stats"""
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
        table.add_column("SPREAD", style="magenta", justify="center")
        
        # Format PNL with color and appropriate precision
        pnl_color = "green" if self.session_pnl >= 0 else "red"
        if abs(self.session_pnl) < 1:
            pnl_text = f"[{pnl_color}]${self.session_pnl:+.4f}[/{pnl_color}]"
        else:
            pnl_text = f"[{pnl_color}]${self.session_pnl:+.2f}[/{pnl_color}]"
        
        # Calculate Cost Per Million (Fees + (-PnL)) per 1M volume
        # Net Cost = Fees - PnL
        net_cost = self.total_fees - self.session_pnl
        if self.total_volume > 0:
            cost_per_m = net_cost / (self.total_volume / 1_000_000)
        else:
            cost_per_m = 0.0
            
        cost_text = f"${cost_per_m:.2f}"
        
        spread_text = f"Mid {self.current_spread:.1f}" if self.current_spread > 0 else "Mid 0"
        
        # Format fees with appropriate precision
        fees_text = f"${self.total_fees:.4f}" if self.total_fees < 1 else f"${self.total_fees:.2f}"
        
        table.add_row(
            f"🔶 {SYMBOL}",
            cost_text,
            f"${self.total_volume:.2f}",
            fees_text,
            pnl_text,
            spread_text
        )
        
        # Volume Projection
        elapsed_hours = (time.time() - self.start_time) / 3600
        if elapsed_hours > 0:
            current_hourly_rate = self.total_volume / elapsed_hours
        else:
            current_hourly_rate = 0
        
        # Add Volume Target Row
        # Add Volume/Hour Row -> Now as Caption
        table.caption = f"\n⏱️  Vol/H estimate: [bold yellow]${current_hourly_rate:.2f}[/bold yellow]"
        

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
        status_table.add_row("Orders", f"{n_bids}B / {n_asks}A")
        status_table.add_row("Fills", f"{self.fills_count} trades")
        status_table.add_row("Status", self.last_status)
        
        # Layout
        layout = Layout()
        layout.split_column(
            Layout(Align.center(table), name="main", size=7),
            Layout(Align.center(status_table), name="status", size=9)
        )
        
        return Panel(
            Group(Align.center(Text.from_markup(logo_content)), layout),
            title=f"[bold cyan]🚀 {self.strategy_name.upper()}[/bold cyan]",
            subtitle=f"[dim]Press Ctrl+C to stop | Refresh: {self.current_refresh_interval:.1f}s[/dim]",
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
        """Run one iteration with Adaptive Smart Refresh. Returns (mid_price, position)"""
        bbo = self.get_bbo()
        if bbo is None: 
            self.last_status = "❌ Failed to fetch price"
            return (0.0, 0.0)
        
        best_bid, best_ask, mid_price = bbo
        
        # Get equity for dashboard
        equity, _, _ = self.get_account_info()
        self.last_equity = equity

        # Get position and unrealized PNL
        position, unrealized_pnl = self.get_position_and_pnl()
        
        # Fetch and update fills from API (volume, fees, realized PNL)
        self.fetch_and_update_fills()

        # --- KILL SWITCH: COST PER MILLION ---
        if self.total_volume > 0:
            net_cost = self.total_fees - self.session_pnl
            cost_per_m = net_cost / (self.total_volume / 1_000_000)
            if cost_per_m > MAX_COST_PER_MILLION and self.fills_count > MIN_FILLS_FOR_KILL_SWITCH:
                self.last_status = f"🛑 KILL SWITCH: Cost/1M (${cost_per_m:.0f}) > {MAX_COST_PER_MILLION}"
                self.cancel_all_orders()
                self.running = False
                return (mid_price, position)
        
        # Update spread for dashboard
        spread_bps = (best_ask - best_bid) / mid_price * 10000
        self.current_spread = spread_bps
        
        # --- SMART REFRESH LOGIC ---
        price_change_pct = 0.0
        is_significant_move = False
        
        if self.last_mid_price is not None:
            price_change_pct = abs(mid_price - self.last_mid_price) / self.last_mid_price
            is_significant_move = price_change_pct >= self.MOVEMENT_THRESHOLD
            
            # --- MOMENTUM / FLASH CRASH PROTECTION ---
            # If price moves TOO fast (e.g. Pump or Dump), we pull orders from the bad side
            is_momentum_flash = price_change_pct >= MOMENTUM_THRESHOLD
        else:
            is_momentum_flash = False
        
        # Check actual open orders on exchange to detect fills
        try:
            open_orders = self.info.open_orders(ACCOUNT_ADDRESS)
            open_oids = {o['oid'] for o in open_orders}
            
            # Count how many of our tracked orders are still alive
            alive_buys = [oid for oid in self.buy_oids if oid in open_oids]
            alive_sells = [oid for oid in self.sell_oids if oid in open_oids]
            
            # If we lost an order (it was filled), we are not balanced/full
            orders_missing = len(alive_buys) < len(self.buy_oids) or len(alive_sells) < len(self.sell_oids)
            
            # Also check if we have any orders at all
            has_orders = len(self.buy_oids) > 0 and len(self.sell_oids) > 0
            
            orders_balanced = not orders_missing and has_orders
        except Exception as e:
            # If check fails, assume balanced to avoid panic loop, but log?
            orders_balanced = len(self.buy_oids) == len(self.sell_oids) and len(self.buy_oids) > 0
        
        # === EXIT LOGIC ===
        need_urgent_exit = False
        need_quick_exit = False  # New: exit faster on small losses
        exit_side = None
        
        if abs(position) > 0.001:
            exit_side = "SELL" if position > 0 else "BUY"
            
            if unrealized_pnl < -self.STOP_LOSS_THRESHOLD:  # $0.50
                need_urgent_exit = True
            elif unrealized_pnl < -0.10:  # $0.10 loss - quick exit
                need_quick_exit = True
                self.last_status = f"Reducing @ ${unrealized_pnl:.2f}"
        
        # Determine refresh strategy
        need_refresh = False
        refresh_reason = ""
        
        if need_urgent_exit:
            # URGENT: Exit at market price NOW
            need_refresh = True
            refresh_reason = f"EXIT {exit_side}"
            self.current_refresh_interval = self.URGENT_REFRESH_INTERVAL
        
        elif need_quick_exit:
            # QUICK: Exit but not at worst price
            need_refresh = True
            refresh_reason = f"Reducing position"
            self.current_refresh_interval = self.URGENT_REFRESH_INTERVAL
        
        elif not orders_balanced:
            # Orders got filled - rebalance
            need_refresh = True
            refresh_reason = f"Rebalancing"
            self.current_refresh_interval = self.BASE_REFRESH_INTERVAL
        
        elif not self.buy_oids and not self.sell_oids:
            # No orders - place initial
            need_refresh = True
            refresh_reason = f"Initial orders"
            self.current_refresh_interval = self.BASE_REFRESH_INTERVAL
        
        elif is_momentum_flash:
            # FLASH MOVE DETECTED
            need_refresh = True
            refresh_reason = f"⚡ FLASH MOVE {price_change_pct*100:.2f}%"
            self.current_refresh_interval = self.URGENT_REFRESH_INTERVAL
            
        elif is_significant_move:
            # Big price move - follow the market
            need_refresh = True
            refresh_reason = f"Move {price_change_pct*100:.2f}%"
            self.current_refresh_interval = self.BASE_REFRESH_INTERVAL
        
        else:
            # Market stable AND no losses - let orders rest for fills
            self.current_refresh_interval = min(
                self.current_refresh_interval + 0.5,
                self.MAX_REFRESH_INTERVAL
            )
            self.last_status = f"💤 Resting @ ${mid_price:.2f}"
            self.last_mid_price = mid_price
            return (mid_price, position)
        
        # --- EXECUTE REFRESH ---
        self.last_bbo = bbo
        self.last_position = position
        self.last_mid_price = mid_price
        
        # Calculate levels
        bid_levels, ask_levels = self.calculate_levels(best_bid, best_ask, position)
        
        # If urgent exit, place ONLY exit order at market - NO new positions
        if need_urgent_exit:
            if exit_side == "SELL":
                ask_levels = [(best_bid, abs(position))]
                bid_levels = []
            else:
                bid_levels = [(best_ask, abs(position))]
                ask_levels = []
        
        # ⚡ MOMENTUM PROTECTION LOGIC
        elif is_momentum_flash:
             # Identify direction
             if mid_price > self.last_mid_price:
                 # PUMP DETECTED -> Danger, pull ASKS, keep BIDS for dip
                 # Or better: Widen asks significantly
                 ask_levels = [] # Pull asks completely to not sell too cheap
                 # Keep bids standard or widen them
             else:
                 # DUMP DETECTED -> Danger, pull BIDS
                 bid_levels = [] # Pull bids completely to not catch throwing knives

        
        elif need_quick_exit:
            if exit_side == "SELL":
                ask_levels = [(best_ask, abs(position))] + ask_levels[:1]
                bid_levels = bid_levels[:1]
            else:
                bid_levels = [(best_bid, abs(position))] + bid_levels[:1]
                ask_levels = ask_levels[:1]
        else:
             can_buy = self.should_quote_buy(position, mid_price)
             can_sell = self.should_quote_sell(position, mid_price)
             if not can_buy: bid_levels = []
             if not can_sell: ask_levels = []

        # --- OPTIMIZATION: Check if we actually need to replace orders ---
        # If current open orders MATCH what we want to place, DO NOTHING to queue priority
        try:
            # We assume open_orders is available, but if loop above failed, fetch it now
            if 'open_orders' not in locals():
                 open_orders = self.info.open_orders(ACCOUNT_ADDRESS)
            
            # Filter only orders for our symbol
            current_ops = []
            for o in open_orders:
                # Handle "US500" vs "km:US500" mismatch
                if o['coin'] == SYMBOL or SYMBOL.endswith(o['coin']):
                    current_ops.append((float(o['limitPx']), float(o['sz']), o['side'] == 'B'))
            
            # Build target set
            target_ops = []
            for p, s in bid_levels:
                target_ops.append((float(p), float(s), True))
            for p, s in ask_levels:
                target_ops.append((float(p), float(s), False))
                
            # Compare Sets (Order doesn't matter)
            # We use a small epsilon for float comparison if needed, but usually exact match works for locally generated vs API
            # Let's use simple set comparison with string formatting to avoid float issues
            
            curr_set = set([f"{p:.2f}_{s:.4f}_{b}" for p,s,b in current_ops])
            targ_set = set([f"{p:.2f}_{s:.4f}_{b}" for p,s,b in target_ops])
            
            if curr_set == targ_set:
                self.last_status = f"✅ Balanced (No Change)"
                return (mid_price, position)
                
        except Exception as e:
            pass # Continue to replace if check fails

        # Cancel existing orders
        self.cancel_all_orders()
        
        self.cancel_all_orders()
        
        # Place new orders
        self.buy_oids, self.sell_oids = self.place_order_batch(bid_levels, ask_levels)
        
        # Update status
        n_bids = len(self.buy_oids)
        n_asks = len(self.sell_oids)
        self.last_status = f"{refresh_reason} → {n_bids}B/{n_asks}A"
        
        return (mid_price, position)
        
    def run(self):
        """Run the market maker with live dashboard"""
        mid_price = 0.0
        position = 0.0
        
        with Live(self.generate_dashboard(mid_price, position), refresh_per_second=4, console=self.console) as live:
            while self.running:
                try:
                    mid_price, position = self.run_iteration()
                    live.update(self.generate_dashboard(mid_price, position))
                    # Use adaptive refresh interval
                    time.sleep(self.current_refresh_interval)
                except KeyboardInterrupt:
                    break
                except Exception as e:
                    self.last_status = f"❌ Error: {str(e)[:30]}"
                    live.update(self.generate_dashboard(mid_price, position))
                    time.sleep(self.BASE_REFRESH_INTERVAL)
        
        self.cancel_all_orders()
        self.console.print("[bold green]✅ All orders cancelled. Goodbye![/bold green]")

# =============================================================================
# MAIN
# =============================================================================

if __name__ == "__main__":
    mm = MarketMaker()
    mm.run()
