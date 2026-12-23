import os
import sqlite3
import json
import logging
import threading
from datetime import datetime
from dotenv import load_dotenv
import sqlite_vec
from sentence_transformers import SentenceTransformer
import numpy as np

# Load environment variables BEFORE importing llm_service
load_dotenv()

from flask import Flask, jsonify, redirect, request
from flask_cors import CORS
from llm_service import generate_combination
from models import Material
import session_page
import canvas
import sessions
from agent_runner import AgentRunner

app = Flask(__name__)
CORS(app, 
     origins=["https://infinitecat.vercel.app", "https://cats.snailbunny.site", "https://cats.shmuh.co", "http://localhost:5173"],
     allow_headers=["Content-Type", "Authorization"],
     methods=["GET", "POST", "OPTIONS"],
     supports_credentials=True,
     max_age=3600)

# Database setup. INFINITECATS_DB (or --db on the command line) points the server at a
# different file, e.g. a scratch database for development.
DB_PATH = os.environ.get('INFINITECATS_DB') or os.path.join(os.path.dirname(__file__), 'global.db')
embedding_model = None  # Will be loaded lazily
_embedding_model_lock = threading.Lock()

def get_db():
    """Get database connection with sqlite-vec support"""
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.enable_load_extension(True)
    sqlite_vec.load(conn)
    conn.enable_load_extension(False)
    return conn

def init_db():
    """Initialize database with materials and combinations tables"""
    conn = get_db()
    cursor = conn.cursor()
    
    # Create materials table
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS materials (
            name TEXT PRIMARY KEY,
            emoji TEXT NOT NULL,
            firstDiscoveredAt TIMESTAMP NOT NULL,
            discoverer TEXT NOT NULL,
            embedding BLOB
        )
    ''')
    
    # Create combinations table
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS combinations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            firstWord TEXT NOT NULL,
            secondWord TEXT NOT NULL,
            resultName TEXT NOT NULL,
            resultEmoji TEXT NOT NULL,
            username TEXT NOT NULL,
            timestamp TIMESTAMP NOT NULL,
            perUserRank INTEGER,
            isDiscovery BOOLEAN NOT NULL,
            FOREIGN KEY(resultName) REFERENCES materials(name)
        )
    ''')
    
    # Create a virtual table for vector search (sqlite-vec requirement)
    try:
        cursor.execute('CREATE VIRTUAL TABLE IF NOT EXISTS material_embeddings USING vec0(name TEXT PRIMARY KEY, embedding float[384])')
    except sqlite3.OperationalError:
        # Table might already exist
        pass
    
    # Insert base elements if they don't exist
    base_elements = [
        ('Fire', '🔥'),
        ('Water', '💧'),
        ('Earth', '🌍'),
        ('Air', '💨')
    ]
    
    for name, emoji in base_elements:
        cursor.execute('SELECT name FROM materials WHERE name = ?', (name,))
        if not cursor.fetchone():
            # Generate embedding for base element
            embedding = generate_embedding(name)
            from sqlite_vec import serialize_float32
            embedding_blob = serialize_float32(embedding)
            
            cursor.execute(
                'INSERT INTO materials (name, emoji, firstDiscoveredAt, discoverer, embedding) VALUES (?, ?, ?, ?, ?)',
                (name, emoji, datetime.now().isoformat(), 'system', embedding_blob)
            )
    
    conn.commit()

    # Study sessions (shared pools, goal words, agents); also adds the session columns to combinations
    sessions.init_tables(conn)
    conn.close()

def get_embedding_model():
    """Lazy load the embedding model"""
    global embedding_model
    # Two threads must not load it at the same time: one of them would fail and lose its embedding
    with _embedding_model_lock:
        if embedding_model is None:
            embedding_model = SentenceTransformer('sentence-transformers/all-MiniLM-L6-v2')
    return embedding_model

def generate_embedding(text: str):
    """Generate embedding for a material name"""
    model = get_embedding_model()
    embedding = model.encode(text, convert_to_tensor=False)
    return embedding

def get_emoji_by_word(word: str) -> str:
    """Retrieve emoji for a word from the database"""
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute('SELECT emoji FROM materials WHERE name = ?', (word,))
    result = cursor.fetchone()
    conn.close()
    return result['emoji'] if result else None

def get_cached_combination(first_word: str, second_word: str) -> dict:
    """
    Retrieve a cached combination from the database.
    Checks both orderings since combination order doesn't matter.
    """
    conn = get_db()
    cursor = conn.cursor()
    
    # Try first ordering
    cursor.execute(
        'SELECT resultName, resultEmoji FROM combinations WHERE firstWord = ? AND secondWord = ? LIMIT 1',
        (first_word, second_word)
    )
    result = cursor.fetchone()
    
    if result:
        conn.close()
        return {'result': result['resultName'], 'emoji': result['resultEmoji']}
    
    # Try reverse ordering
    cursor.execute(
        'SELECT resultName, resultEmoji FROM combinations WHERE firstWord = ? AND secondWord = ? LIMIT 1',
        (second_word, first_word)
    )
    result = cursor.fetchone()
    
    conn.close()
    
    if result:
        return {'result': result['resultName'], 'emoji': result['resultEmoji']}
    
    return None

def cache_combination(first_word: str, second_word: str, result: str, emoji: str):
    """Cache a new combination in the database"""
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute(
        'INSERT INTO word_cache (first_word, second_word, result, emoji) VALUES (?, ?, ?, ?)',
        (first_word, second_word, result, emoji)
    )
    conn.commit()
    conn.close()

def log_combination(first_word: str, second_word: str, result_name: str, result_emoji: str, username: str, per_user_rank: int, is_discovery: bool,
                    session_code: str = None, actor_type: str = None):
    """Log a combination event to the database. session_code/actor_type are only set for study sessions."""
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute(
        'INSERT INTO combinations (firstWord, secondWord, resultName, resultEmoji, username, timestamp, perUserRank, isDiscovery, sessionCode, actorType) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
        (first_word, second_word, result_name, result_emoji, username, datetime.now().isoformat(), per_user_rank, is_discovery, session_code, actor_type)
    )
    conn.commit()
    conn.close()

def add_material(name: str, emoji: str, discoverer: str):
    """Add a new material to the database with embedding"""
    embedding = generate_embedding(name)
    from sqlite_vec import serialize_float32
    embedding_blob = serialize_float32(embedding)
    
    conn = get_db()
    cursor = conn.cursor()
    
    # Check if material already exists
    cursor.execute('SELECT name FROM materials WHERE name = ?', (name,))
    if cursor.fetchone():
        conn.close()
        return False  # Already exists
    
    # Insert into materials table
    cursor.execute(
        'INSERT INTO materials (name, emoji, firstDiscoveredAt, discoverer, embedding) VALUES (?, ?, ?, ?, ?)',
        (name, emoji, datetime.now().isoformat(), discoverer, embedding_blob)
    )
    
    conn.commit()
    conn.close()
    return True

def get_per_user_rank(first_word: str, second_word: str, username: str, session_code: str = None) -> int:
    """
    Calculate per-user rank based on parent materials for a specific user.
    In a study session the parents are looked up across the whole session, because with a
    shared word pool a parent may have been made by a teammate.
    """
    conn = get_db()
    cursor = conn.cursor()

    if session_code:
        scope_sql, scope_value = 'sessionCode = ?', session_code
    else:
        scope_sql, scope_value = 'username = ?', username
    
    # Get min rank of the two parent words for this user (default to 0 for base elements)
    # Use COLLATE NOCASE for case-insensitive matching to handle materials with spaces and different casing
    cursor.execute(f'SELECT MIN(perUserRank) as min_rank FROM combinations WHERE resultName = ? COLLATE NOCASE AND {scope_sql}', (first_word, scope_value))
    first_rank_result = cursor.fetchone()
    first_rank = first_rank_result['min_rank'] if first_rank_result['min_rank'] is not None else 0
    
    cursor.execute(f'SELECT MIN(perUserRank) as min_rank FROM combinations WHERE resultName = ? COLLATE NOCASE AND {scope_sql}', (second_word, scope_value))
    second_rank_result = cursor.fetchone()
    second_rank = second_rank_result['min_rank'] if second_rank_result['min_rank'] is not None else 0
    
    conn.close()
    
    # Per-user rank is max of parents + 1 (i.e. the depth in the user's discovery tree)
    return max(first_rank, second_rank) + 1

def get_material_distance(material1: str, material2: str) -> dict:
    """
    Calculate cosine similarity distance between two materials' embeddings.
    Returns a dict with similarity score (0-1, where 1 = identical).
    """
    conn = get_db()
    cursor = conn.cursor()
    
    # Retrieve embeddings for both materials
    cursor.execute('SELECT embedding FROM materials WHERE name = ?', (material1,))
    result1 = cursor.fetchone()
    
    cursor.execute('SELECT embedding FROM materials WHERE name = ?', (material2,))
    result2 = cursor.fetchone()
    
    conn.close()
    
    if not result1 or not result2:
        return {'error': 'One or both materials not found', 'similarity': None}
    
    # Deserialize embeddings from BLOB (float32 array)
    embedding1 = np.frombuffer(result1['embedding'], dtype=np.float32)
    embedding2 = np.frombuffer(result2['embedding'], dtype=np.float32)
    
    # Calculate cosine similarity manually: (a · b) / (||a|| * ||b||)
    dot_product = np.dot(embedding1, embedding2)
    norm1 = np.linalg.norm(embedding1)
    norm2 = np.linalg.norm(embedding2)
    similarity = float(dot_product / (norm1 * norm2))
    
    return {'material1': material1, 'material2': material2, 'similarity': similarity}

def get_material_distance_to_avg(material1: str, material2: str, material3: str) -> tuple[float, float, float]:
    """ calculate the cosine similarity distance between each material and the average embedding of the three materials """
    conn = get_db()
    cursor = conn.cursor()
    
    # Retrieve embeddings for all three materials
    cursor.execute('SELECT embedding FROM materials WHERE name = ?', (material1,))
    result1 = cursor.fetchone()
    
    cursor.execute('SELECT embedding FROM materials WHERE name = ?', (material2,))
    result2 = cursor.fetchone()
    
    cursor.execute('SELECT embedding FROM materials WHERE name = ?', (material3,))
    result3 = cursor.fetchone()
    
    conn.close()
    
    if not result1 or not result2 or not result3:
        return (None, None, None)
    
    # Deserialize embeddings from BLOB (float32 array)
    embedding1 = np.frombuffer(result1['embedding'], dtype=np.float32)
    embedding2 = np.frombuffer(result2['embedding'], dtype=np.float32)
    embedding3 = np.frombuffer(result3['embedding'], dtype=np.float32)
    
    # Calculate average embedding
    avg_embedding = (embedding1 + embedding2 + embedding3) / 3.0
    
    def cosine_similarity(a: np.ndarray, b: np.ndarray) -> float:
        dot_product = np.dot(a, b)
        norm_a = np.linalg.norm(a)
        norm_b = np.linalg.norm(b)
        return float(dot_product / (norm_a * norm_b))
    
    sim1 = (1 - cosine_similarity(embedding1, avg_embedding))/2
    sim2 = (1 - cosine_similarity(embedding2, avg_embedding))/2
    sim3 = (1 - cosine_similarity(embedding3, avg_embedding))/2
    # print(f"Distances to avg for {material1}, {material2}, {material3}: {sim1}, {sim2}, {sim3}")
    return (sim1, sim2, sim3)

def get_material_distance_LA(material1: str, material2: str, material3: str) -> tuple[float, float, float]:
    """ calculate the distances needed for the ternary connection so that the sum of each route is the distance between the two materials """
    # ab = get_material_distance(material1, material2).get('similarity')
    # ac = get_material_distance(material1, material3).get('similarity')
    # bc = get_material_distance(material2, material3).get('similarity')
    conn = get_db()
    cursor = conn.cursor()
    
    # Retrieve embeddings for all three materials
    cursor.execute('SELECT embedding FROM materials WHERE name = ?', (material1,))
    result1 = cursor.fetchone()
    
    cursor.execute('SELECT embedding FROM materials WHERE name = ?', (material2,))
    result2 = cursor.fetchone()
    
    cursor.execute('SELECT embedding FROM materials WHERE name = ?', (material3,))
    result3 = cursor.fetchone()
    
    conn.close()
    
    if not result1 or not result2 or not result3:
        return (None, None, None)
    
    # Deserialize embeddings from BLOB (float32 array)
    embedding1 = np.frombuffer(result1['embedding'], dtype=np.float32)
    embedding2 = np.frombuffer(result2['embedding'], dtype=np.float32)
    embedding3 = np.frombuffer(result3['embedding'], dtype=np.float32)
    def cosine_similarity(a: np.ndarray, b: np.ndarray) -> float:
        dot_product = np.dot(a, b)
        norm_a = np.linalg.norm(a)
        norm_b = np.linalg.norm(b)
        return float(dot_product / (norm_a * norm_b))
    # ab = float(np.linalg.norm(embedding1 - embedding2))
    # ac = float(np.linalg.norm(embedding1 - embedding3))
    # bc = float(np.linalg.norm(embedding2 - embedding3))
    ab = (1 - cosine_similarity(embedding1, embedding2))/2
    ac = (1 - cosine_similarity(embedding1, embedding3))/2
    bc = (1 - cosine_similarity(embedding2, embedding3))/2
    try:
        c = (bc + ac - ab) / 2
        a = ac - c
        b = ab - ac + c
        # print(f"LA Distances for {material1}, {material2}, {material3}: {a}, {b}, {c}")
        return (a, b, c)
    except Exception as e:
        print(f"Error calculating LA distances for {material1}, {material2}, {material3}: {ab}, {ac}, {bc} -- {e}")
        return (None, None, None)

def _background_add_material_and_log(first_word: str, second_word: str, result_name: str, result_emoji: str, username: str, is_discovery: bool):
    """Background task: generate embedding, add material, and log combination"""
    try:
        # Add material with embedding (slow)
        if is_discovery:
            add_material(result_name, result_emoji, username)
        
        # Log the combination (fast, but do in background too to keep response time minimal)
        per_user_rank = get_per_user_rank(first_word, second_word, username)
        log_combination(first_word, second_word, result_name, result_emoji, username, per_user_rank, is_discovery)
    except Exception as e:
        print(f"Error in background task: {e}")

def _background_add_material(result_name: str, result_emoji: str, username: str):
    """Background task: generate the embedding and add the material"""
    try:
        add_material(result_name, result_emoji, username)
    except Exception as e:
        print(f"Error in background task: {e}")

# One lock per unordered pair, so two session members combining the same new pair at the
# same moment make one LLM call and get the same result.
_pair_locks: dict = {}
_pair_locks_guard = threading.Lock()

def _pair_lock(first_word: str, second_word: str) -> threading.Lock:
    key = tuple(sorted((first_word.lower(), second_word.lower())))
    with _pair_locks_guard:
        return _pair_locks.setdefault(key, threading.Lock())

def normalize_input_word(word: str) -> str:
    """How combine inputs are written to the log and looked up in the cache: lowercase, first letter capitalized."""
    word = word.strip().lower()
    return word[0].upper() + word[1:] if word else ''

def craft_new_word(first_word: str, second_word: str, username: str = None,
                   session_code: str = None, actor_type: str = None) -> dict:
    """
    Craft a new word by combining two words.
    Checks cache first, then generates using LLM if not cached.
    Returns result immediately with isDiscovery flag.
    
    If username is provided, spawns background task to log to database.
    If username is None, just returns LLM result without any database logging.
    isDiscovery = true only if this material has never been discovered by anyone.

    In a study session (session_code set) the combination is logged before returning, under a
    per-pair lock, so teammates who combine the same pair next always hit the cache.
    """
    if session_code:
        with _pair_lock(first_word, second_word):
            return _craft_new_word(first_word, second_word, username, session_code, actor_type)
    return _craft_new_word(first_word, second_word, username)

def _log_now(first_word: str, second_word: str, result_name: str, result_emoji: str, username: str,
             is_discovery: bool, session_code: str, actor_type: str):
    """Session path: write the combination log synchronously; only the embedding runs in the background."""
    per_user_rank = get_per_user_rank(first_word, second_word, username, session_code)
    log_combination(first_word, second_word, result_name, result_emoji, username, per_user_rank, is_discovery,
                    session_code, actor_type)
    if is_discovery:
        threading.Thread(target=_background_add_material, args=(result_name, result_emoji, username), daemon=True).start()

def _craft_new_word(first_word: str, second_word: str, username: str = None,
                    session_code: str = None, actor_type: str = None) -> dict:
    # Check cache
    cached = get_cached_combination(first_word, second_word)
    if cached:
        if session_code:
            _log_now(first_word, second_word, cached['result'], cached['emoji'], username, False, session_code, actor_type)
        # Spawn background task to log only if username is provided
        elif username:
            thread = threading.Thread(
                target=_background_add_material_and_log,
                args=(first_word, second_word, cached['result'], cached['emoji'], username, False),
                daemon=True
            )
            thread.start()
        return {**cached, 'isDiscovery': False}
    
    # Generate new combination
    combination = generate_combination(first_word, second_word)

    if combination and combination['result']:
        result_name = combination['result']
        result_emoji = combination['emoji']
        
        # Only check discovery status if username is provided
        is_discovery = False
        if username:
            conn = get_db()
            cursor = conn.cursor()
            cursor.execute('SELECT name FROM materials WHERE name = ?', (result_name,))
            is_discovery = cursor.fetchone() is None
            # if it's not a discovery use the existing emoji from the db
            if not is_discovery:
                cursor.execute('SELECT emoji FROM materials WHERE name = ?', (result_name,))
                existing = cursor.fetchone()
                if existing:
                    result_emoji = existing['emoji']
            conn.close()
        
        if session_code:
            _log_now(first_word, second_word, result_name, result_emoji, username, is_discovery, session_code, actor_type)
        # Spawn background task for embedding generation and logging only if username is provided
        elif username:
            thread = threading.Thread(
                target=_background_add_material_and_log,
                args=(first_word, second_word, result_name, result_emoji, username, is_discovery),
                daemon=True
            )
            thread.start()
        
        # Return result immediately with isDiscovery flag
        return {'result': result_name, 'emoji': result_emoji, 'isDiscovery': is_discovery}
    
    # Return empty result if generation failed
    return {'result': '', 'emoji': '', 'isDiscovery': False}

def get_nodes_and_edges(username: str | None = None):
    """Retrieve full graph nodes/edges for username. Frontend handles timeline filtering."""
    scope = f"user={username}" if username else "all users"
    print(f"Fetching full graph data from database for {scope}...")

    # Pull combinations scoped to a specific user when username is provided
    conn = get_db()
    cursor = conn.cursor()
    if username:
        cursor.execute(
            'SELECT id, firstWord, secondWord, resultName, resultEmoji, perUserRank, username FROM combinations WHERE username = ? ORDER BY id',
            (username,)
        )
    else:
        cursor.execute('SELECT id, firstWord, secondWord, resultName, resultEmoji, perUserRank, username FROM combinations ORDER BY id')
    rows = cursor.fetchall()
    conn.close()
    
    nodes: dict[str, dict] = {}
    edges = []

    # Always include base materials as nodes first
    base_materials = ['Fire', 'Water', 'Earth', 'Air']
    for base_mat in base_materials:
        emoji = get_emoji_by_word(base_mat) or '❓'
        nodes[base_mat] = {
            'id': base_mat,
            'label': base_mat,
            'emoji': emoji
        }
    
    # needed_names = set(base_materials)

    # for row in rows:
    #     needed_names.update([row['firstWord'], row['secondWord'], row['resultName']])

    # # Fetch emojis for needed materials in a single query
    # materials = []
    # if needed_names:
    #     placeholders = ','.join(['?'] * len(needed_names))
    #     conn = get_db()
    #     cursor = conn.cursor()
    #     cursor.execute(f'SELECT name, emoji FROM materials WHERE name IN ({placeholders})', tuple(needed_names))
    #     materials = cursor.fetchall()
    #     conn.close()

    # # Update nodes with materials from database (overwrites base materials if they exist in DB)
    # for material in materials:
    #     nodes[material['name']] = {
    #         'id': material['name'],
    #         'label': material['name'],
    #         'emoji': material['emoji']
    #     }

    # Build edges and recipe map (for finding shortest path to goal)
    recipe_map = {}  # material -> (component1, component2, perUserRank)
    
    for row in rows:
        first_word = row['firstWord'].title()
        second_word = row['secondWord'].title()
        result_name = row['resultName'].title()
        per_user_rank = row['perUserRank']
        print(f"Processing combination: {first_word} + {second_word} -> {result_name} (rank {per_user_rank})")

        if first_word not in nodes:
            nodes[first_word] = {'id': first_word, 'label': first_word, 'emoji': get_emoji_by_word(first_word) or '❓'}
        if second_word not in nodes:
            nodes[second_word] = {'id': second_word, 'label': second_word, 'emoji': get_emoji_by_word(second_word) or '❓'}
        if result_name not in nodes:
            result_emoji = row['resultEmoji']
            nodes[result_name] = {'id': result_name, 'label': result_name, 'emoji': result_emoji}

        # Track recipe with lowest perUserRank for each material
        if result_name not in recipe_map or per_user_rank < recipe_map[result_name][2]:
            recipe_map[result_name] = (first_word, second_word, per_user_rank)

        # Calculate distance between materials and their average
        distancefrom1, distancefrom2, distanceto = get_material_distance_LA(first_word, second_word, result_name)
        # distancefrom1, distancefrom2, distanceto = (1,1,1)  # placeholder values for now

        edges.append({
            'from1': first_word,
            'from2': second_word,
            'to': result_name,
            'distanceFrom1': distancefrom1,
            'distanceFrom2': distancefrom2,
            'distanceTo': distanceto,
            'username': row['username']
        })
    
    print(f"Fetched {len(nodes)} nodes and {len(edges)} edges for {scope}.")
    return list(nodes.values()), edges
    
@app.route('/api/graph', methods=['GET'])
def get_graph_data():
    username = request.args.get('username')
    nodes, edges = get_nodes_and_edges(username)
    return jsonify({'nodes': nodes, 'links': edges})

@app.route('/', methods=['GET'])
def index():
    # TODO: replace with an info HTML page
    return redirect('https://github.com/s-almeda/infiniteCATs', code=302)

@app.route('/demo', methods=['GET'])
def demo():
    return redirect('https://infinitecat.vercel.app/', code=302)

@app.route('/api/materials', methods=['GET'])
def get_available_materials():
    """Get all discovered materials"""
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute('SELECT name, emoji FROM materials ORDER BY name')
    materials = cursor.fetchall()
    conn.close()

    return jsonify({
        'materials': [{'name': m['name'], 'emoji': m['emoji']} for m in materials]
    })

@app.route('/', methods=['POST'])
def combine_custom_words():
    """Combine two custom words"""
    data = request.get_json()
    
    if not data or 'first' not in data or 'second' not in data:
        return jsonify({'error': 'Missing first or second word'}), 400
    
    first_word = normalize_input_word(data['first'])
    second_word = normalize_input_word(data['second'])
    username = data.get('username')  # None if not provided
    
    if not first_word or not second_word:
        return jsonify({'error': 'Words cannot be empty'}), 400
    
    result = craft_new_word(first_word, second_word, username)
    return jsonify(result)

@app.route('/health', methods=['GET'])
def health_check():
    """Health check endpoint"""
    return jsonify({'status': 'ok'})

@app.route('/api/distance', methods=['POST'])
def get_distance():
    """
    Calculate cosine similarity distance between two materials.
    Request: POST /api/distance
    Body: {"material1": "Fire", "material2": "Water"}
    Response: {"material1": "Fire", "material2": "Water", "similarity": 0.42}
    """
    data = request.get_json()
    
    if not data or 'material1' not in data or 'material2' not in data:
        return jsonify({'error': 'Missing material1 or material2'}), 400
    
    material1 = data['material1'].strip()
    material2 = data['material2'].strip()
    
    if not material1 or not material2:
        return jsonify({'error': 'Material names cannot be empty'}), 400
    
    result = get_material_distance(material1, material2)
    return jsonify(result)

@app.route('/api/user-materials', methods=['GET'])
def get_user_materials():
    """
    Get all materials discovered by a specific user.
    Query param: username=shm
    Response: {"materials": [{"name": "Steam", "emoji": "🌫️"}, ...]}
    """
    username = request.args.get('username')
    
    if not username:
        return jsonify({'error': 'Missing username parameter'}), 400
    
    conn = get_db()
    cursor = conn.cursor()
    
    # Get all unique materials discovered by this user (from combinations table)
    cursor.execute(
        'SELECT DISTINCT resultName, resultEmoji FROM combinations WHERE username = ? ORDER BY resultName',
        (username,)
    )
    rows = cursor.fetchall()
    conn.close()
    
    materials = [{'name': row['resultName'], 'emoji': row['resultEmoji']} for row in rows]
    
    return jsonify({'materials': materials})

@app.route('/api/community-embedding-stats', methods=['POST'])
def get_community_embedding_stats():
    """
    Compute embedding statistics for each community.
    Request: POST /api/community-embedding-stats
    Body: {"communities": {"Fire": 1, "Water": 1, "Steam": 2, ...}}
    Response: {"stats": {1: {"avgDistance": 0.42, "stdDistance": 0.15}, 2: {...}}}
    
    For each community, computes:
    - avgDistance: average pairwise cosine distance between all node embeddings
    - stdDistance: standard deviation of pairwise distances
    """
    data = request.get_json()
    
    if not data or 'communities' not in data:
        return jsonify({'error': 'Missing communities parameter'}), 400
    
    communities = data['communities']  # {materialName: communityId}
    
    # Group materials by community
    comm_to_materials = {}
    for material_name, comm_id in communities.items():
        comm_id_str = str(comm_id)  # JSON keys are strings
        if comm_id_str not in comm_to_materials:
            comm_to_materials[comm_id_str] = []
        comm_to_materials[comm_id_str].append(material_name)
    
    # Fetch embeddings for all materials
    all_materials = list(communities.keys())
    if not all_materials:
        return jsonify({'stats': {}})
    
    conn = get_db()
    cursor = conn.cursor()
    
    placeholders = ','.join(['?'] * len(all_materials))
    cursor.execute(f'SELECT name, embedding FROM materials WHERE name IN ({placeholders})', tuple(all_materials))
    rows = cursor.fetchall()
    conn.close()
    
    # Parse embeddings (stored as float32 BLOBs)
    embeddings = {}
    for row in rows:
        if row['embedding']:
            try:
                # Embeddings are stored as raw float32 bytes
                emb = np.frombuffer(row['embedding'], dtype=np.float32)
                embeddings[row['name']] = emb
            except:
                pass
    
    # Compute stats for each community
    stats = {}
    all_centroids = {}  # Store for inter-community comparison

    for name, emb in list(embeddings.items())[:5]:
        print(f"{name}: norm = {np.linalg.norm(emb):.4f}")
    
    for comm_id, materials in comm_to_materials.items():
        # Get embeddings for this community's materials
        comm_embeddings = [embeddings[m] for m in materials if m in embeddings]
        
        if len(comm_embeddings) < 2:
            stats[comm_id] = {
                'avgDistToCentroid': 0,
                'stdDistToCentroid': 0,
                'maxDistToCentroid': 0,
                'count': len(comm_embeddings)
            }
            if len(comm_embeddings) == 1:
                all_centroids[comm_id] = comm_embeddings[0]
            continue
        
        # Stack into matrix for easier computation
        emb_matrix = np.vstack(comm_embeddings)
        
        # Compute centroid (mean embedding) and normalize it
        centroid = np.mean(emb_matrix, axis=0)
        centroid_norm = centroid / (np.linalg.norm(centroid) + 1e-10)
        all_centroids[comm_id] = centroid_norm
        
        # Cosine distance to centroid (better for normalized embeddings)
        def cosine_distance(a, b):
            cos_sim = np.dot(a, b) / (np.linalg.norm(a) * np.linalg.norm(b) + 1e-10)
            return 1 - cos_sim  # 0 = identical, 1 = orthogonal, 2 = opposite
        
        dists_to_centroid = [cosine_distance(emb, centroid_norm) for emb in comm_embeddings]
        avg_dist_to_centroid = float(np.mean(dists_to_centroid))
        max_dist_to_centroid = float(np.max(dists_to_centroid))
        std_dist_to_centroid = float(np.std(dists_to_centroid))
        
        stats[comm_id] = {
            'avgDistToCentroid': avg_dist_to_centroid,  # avg cosine distance to center (main spread measure)
            'stdDistToCentroid': std_dist_to_centroid,  # uniformity of spread
            'maxDistToCentroid': max_dist_to_centroid,  # "radius" of community
            'count': len(comm_embeddings)
        }
    
    # Compute inter-community distances (how separated are communities?)
    avg_inter_community_dist = 0
    if len(all_centroids) >= 2:
        centroid_list = list(all_centroids.values())
        inter_dists = []
        for i in range(len(centroid_list)):
            for j in range(i + 1, len(centroid_list)):
                # Cosine distance between centroids
                cos_sim = np.dot(centroid_list[i], centroid_list[j]) / (np.linalg.norm(centroid_list[i]) * np.linalg.norm(centroid_list[j]) + 1e-10)
                inter_dists.append(1 - cos_sim)
        avg_inter_community_dist = float(np.mean(inter_dists))
    
    return jsonify({'stats': stats, 'avgInterCommunityDistance': avg_inter_community_dist})

def _session_craft(first_word: str, second_word: str, username: str = None,
                   session_code: str = None, actor_type: str = None) -> dict:
    """Combine for study sessions: same input normalization, cache and LLM as the free-play endpoint."""
    return craft_new_word(normalize_input_word(first_word), normalize_input_word(second_word),
                          username, session_code, actor_type)

# Agents that the backend runs itself. AGENT_MODEL, AGENT_LLM_BASE_URL and AGENT_LLM_API_KEY choose their
# model; the default is the game's own. AGENT_MAX_TURNS limits how long they work on one goal.
agent_runner = AgentRunner(get_db, _session_craft, max_turns=int(os.environ.get('AGENT_MAX_TURNS', '30')))

# Session routes (/api/session/*) for humans and the agent API (/api/agent/*)
sessions.register_session_routes(
    app, get_db, _session_craft,
    agent_combines_per_minute=int(os.environ.get('AGENT_COMBINES_PER_MINUTE', '120')),
    runner=agent_runner
)
# Shared 2D scratch area (/api/session/<code>/canvas)
canvas.register_canvas_routes(app, get_db, _session_craft)
# Quick session making page (/api/sessions), off unless SESSION_PAGE_PWD is set
session_page.register_session_page_routes(app, get_db)

class _HidePolling(logging.Filter):
    """Clients poll the shared canvas several times a second; keep successful polls out of the dev log."""
    def filter(self, record):
        message = record.getMessage()
        return not ('"GET /api/session/' in message and '/canvas?' in message and '" 200 ' in message)

logging.getLogger('werkzeug').addFilter(_HidePolling())

if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description='InfiniteCATs backend')
    parser.add_argument('--db', help='SQLite database file (default: global.db next to app.py, or INFINITECATS_DB)')
    parser.add_argument('--port', type=int, default=int(os.environ.get('PORT', '3000')))
    args = parser.parse_args()
    if args.db:
        DB_PATH = os.path.abspath(args.db)
    init_db()
    # Continue agents that were working when the backend stopped. In debug mode Flask runs this file
    # twice, and only the second process (WERKZEUG_RUN_MAIN) serves requests.
    debug = os.environ.get('FLASK_DEBUG', '').lower() in ('1', 'true', 'yes', 'on')
    if not debug or os.environ.get('WERKZEUG_RUN_MAIN') == 'true':
        agent_runner.resume()
    # Localhost only: nginx is the public entry point. Debug mode comes from FLASK_DEBUG.
    app.run(host='127.0.0.1', port=args.port)
