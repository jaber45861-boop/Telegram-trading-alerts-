import json
import os
from typing import Dict, List, Any
from config import STORAGE_FILE, DEFAULT_TOKENS

# Monitoring-state file (overridable via env — e.g. /tmp on serverless platforms)
STATE_FILE = os.getenv("STATE_FILE", "state.json")


def load_tokens() -> List[Dict[str, Any]]:
    """Load monitored tokens from JSON file. If file doesn't exist, create it with defaults."""
    if not os.path.exists(STORAGE_FILE):
        save_tokens(DEFAULT_TOKENS)
        return DEFAULT_TOKENS.copy()

    try:
        with open(STORAGE_FILE, 'r', encoding='utf-8') as f:
            data = json.load(f)
            if not data:
                save_tokens(DEFAULT_TOKENS)
                return DEFAULT_TOKENS.copy()
            return data
    except (json.JSONDecodeError, IOError) as e:
        print(f"Error loading tokens from {STORAGE_FILE}: {e}. Using defaults.")
        save_tokens(DEFAULT_TOKENS)
        return DEFAULT_TOKENS.copy()


def save_tokens(tokens: List[Dict[str, Any]]) -> bool:
    """Save monitored tokens to JSON file using atomic write."""
    try:
        tmp_path = STORAGE_FILE + ".tmp"
        with open(tmp_path, 'w', encoding='utf-8') as f:
            json.dump(tokens, f, ensure_ascii=False, indent=2)
        os.replace(tmp_path, STORAGE_FILE)
        return True
    except IOError as e:
        print(f"Error saving tokens to {STORAGE_FILE}: {e}")
        return False


def load_state() -> Dict[str, Dict[str, Any]]:
    """Load monitoring state (peak_price, last_alert_time, pool) from JSON file."""
    state_file = STATE_FILE
    if not os.path.exists(state_file):
        return {}

    try:
        with open(state_file, 'r', encoding='utf-8') as f:
            return json.load(f)
    except (json.JSONDecodeError, IOError) as e:
        print(f"Error loading state from {state_file}: {e}")
        return {}


def save_state(state: Dict[str, Dict[str, Any]]) -> bool:
    """Save monitoring state to JSON file using atomic write."""
    state_file = STATE_FILE
    try:
        tmp_path = state_file + ".tmp"
        with open(tmp_path, 'w', encoding='utf-8') as f:
            json.dump(state, f, ensure_ascii=False, indent=2)
        os.replace(tmp_path, state_file)
        return True
    except IOError as e:
        print(f"Error saving state to {state_file}: {e}")
        return False


def add_token(tokens: List[Dict[str, Any]], new_token: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Add a new token to the monitoring list if it doesn't already exist."""
    for token in tokens:
        if token["name"].lower() == new_token["name"].lower() or token["contract"] == new_token["contract"]:
            return tokens  # Token already exists
    tokens.append(new_token)
    save_tokens(tokens)
    return tokens


def remove_token(tokens: List[Dict[str, Any]], name: str) -> List[Dict[str, Any]]:
    """Remove a token from the monitoring list by name."""
    tokens = [t for t in tokens if t["name"].lower() != name.lower()]
    save_tokens(tokens)
    return tokens


def reset_peak(state: Dict[str, Dict[str, Any]], name: str) -> Dict[str, Dict[str, Any]]:
    """Reset the peak price for a specific token."""
    if name in state:
        state[name]["peak_price"] = 0.0
        save_state(state)
    return state
