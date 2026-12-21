-- Base D1 du service cloud (mêmes tables que la base SQLite du Raspberry,
-- plus « appareils » qui remplace la mémoire vive du collecteur).
-- Données minimales : aucune donnée d'identité (nom, adresse, e-mail) n'est stockée ici.

CREATE TABLE IF NOT EXISTS mesures_minute (
    appareil TEXT NOT NULL,
    voie     INTEGER NOT NULL,
    ts       INTEGER NOT NULL,          -- début de la minute, secondes Unix (UTC)
    p_moy    REAL, p_max REAL, i_moy REAL, v_moy REAL,
    wh       REAL,                      -- énergie consommée pendant la minute
    n        INTEGER,                   -- nombre de messages agrégés
    PRIMARY KEY (appareil, voie, ts)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS energie_jour (
    appareil TEXT NOT NULL,
    voie     INTEGER NOT NULL,
    jour     TEXT NOT NULL,             -- date locale AAAA-MM-JJ
    wh_hp    REAL NOT NULL DEFAULT 0,
    wh_hc    REAL NOT NULL DEFAULT 0,
    PRIMARY KEY (appareil, voie, jour)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS voies (
    appareil TEXT NOT NULL,
    voie     INTEGER NOT NULL,
    nom      TEXT,
    PRIMARY KEY (appareil, voie)
) WITHOUT ROWID;

-- noms choisis dans le site : ils priment sur ceux envoyés par l'ESP32
CREATE TABLE IF NOT EXISTS voies_perso (
    appareil TEXT NOT NULL,
    voie     INTEGER NOT NULL,
    nom      TEXT NOT NULL,
    PRIMARY KEY (appareil, voie)
) WITHOUT ROWID;

-- dernier message de chaque boîtier (vue « en direct ») et référence pour l'énergie
CREATE TABLE IF NOT EXISTS appareils (
    appareil TEXT PRIMARY KEY,
    boot     INTEGER,                   -- identifiant de démarrage de l'ESP32
    wh       TEXT,                      -- JSON {voie: cumul Wh reçu}
    derniere TEXT,                      -- JSON du dernier message
    recu_a   REAL                       -- secondes Unix
) WITHOUT ROWID;
