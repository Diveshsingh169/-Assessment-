import pandas as pd
import faiss
import numpy as np
import pickle
from sentence_transformers import SentenceTransformer

# ==============================
# CONFIG
# ==============================
CSV_FILE = "lexaloffle_pico8_games1.csv"
INDEX_FILE = "pico8_rag.index"
METADATA_FILE = "pico8_metadata.pkl"

# ==============================
# LOAD DATA
# ==============================
df = pd.read_csv(CSV_FILE)

# Fill missing values
df = df.fillna("")

# ==============================
# COMBINE TEXT FOR EMBEDDING
# ==============================
def combine_text(row):
    return f"""
    Game: {row['Name of game']}
    Author: {row['Name of author']}
    Description: {row['Game description']}
    Comments: {row['Top-5 comment']}
    """

df["combined"] = df.apply(combine_text, axis=1)

# ==============================
# LOAD EMBEDDING MODEL
# ==============================
model = SentenceTransformer("all-MiniLM-L6-v2")

# ==============================
# CREATE EMBEDDINGS
# ==============================
print("Generating embeddings...")
embeddings = model.encode(df["combined"].tolist(), show_progress_bar=True)

embeddings = np.array(embeddings).astype("float32")

# ==============================
# CREATE FAISS INDEX
# ==============================
dimension = embeddings.shape[1]
index = faiss.IndexFlatL2(dimension)
index.add(embeddings)

# ==============================
# SAVE DATABASE
# ==============================
faiss.write_index(index, INDEX_FILE)

with open(METADATA_FILE, "wb") as f:
    pickle.dump(df.to_dict("records"), f)

print("✅ RAG Database Created Successfully!")
print(f"Index saved as: {INDEX_FILE}")
print(f"Metadata saved as: {METADATA_FILE}")