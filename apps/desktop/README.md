# apps/desktop — Zapp pour PC

Enveloppe Electron de l'interface (`packages/ui`) : même interface 10 pieds, dans une fenêtre agrandie avec sa barre de titre.

## Commandes

```bash
pnpm --filter @zapp/desktop start   # construit l'UI et lance l'app
pnpm --filter @zapp/desktop dev     # contre `pnpm dev` (http://localhost:5173), en fenêtre
pnpm --filter @zapp/desktop smoke   # test de fumée : CORS, secrets, chargement de l'UI
pnpm --filter @zapp/desktop dist    # installateur Windows dans release/
```

## Dernière version validée

Le dossier `release/latest/` contient le dernier build testé dont la PR est fusionnée.
Pour lancer directement cette version, utiliser `release/latest/win-unpacked/Zapp.exe`.
Pour mettre à jour l'application installée, lancer l'installateur `Zapp Setup <version>.exe`
dans `release/latest/`, puis utiliser le raccourci habituel de Zapp.

Les builds candidats sont préparés dans un dossier distinct avec
`electron-builder --win --config.directories.output=release/<candidat>` après construction
de l'UI. Après validation et fusion, promouvoir les binaires testés dans `latest`, vérifier
leurs empreintes SHA-256, puis supprimer les anciens builds remplacés. Une fusion Git seule
ne met pas à jour les exécutables ni l'application installée.

## Ce qu'apporte Electron

- **Flux IPTV sans CORS** : les réponses des serveurs reçoivent les en-têtes CORS manquants. La sécurité web reste active (pas de `webSecurity: false`)
- **User-Agent** : celui de VLC par défaut, que la plupart des fournisseurs acceptent. On peut le changer avec `ZAPP_USER_AGENT`
- **Identifiants chiffrés** : `window.zappSecrets` (preload), qui s'appuie sur `safeStorage` (DPAPI sous Windows) et stocke dans `%APPDATA%/Zapp/secrets.json`
- **Fermer** : la croix de la fenêtre, ou Échap à l'accueil puis « Oui ». **F11** bascule le plein écran ; ailleurs, Échap reste le « Retour » de l'app

L'installateur n'est pas signé : Windows SmartScreen demandera une confirmation au premier lancement.

## Fluidité (NVIDIA VFG, expérimental)

Dans le lecteur, **→** (ou la pastille « Désactivée › » du bandeau) ouvre le menu Fluidité :
Désactivée, ×2, ×3, ×4. Le choix ne vaut que pour la chaîne en cours : changer de chaîne revient
à l'image d'origine, le zapping garde sa vitesse.

- `vfg.cjs` lance `vfg/engine.py` (un processus par chaîne traitée). Le moteur lit la chaîne
  (PyAV), désentrelace si besoin (bwdif, une image par trame), génère les images intermédiaires
  avec NVIDIA Video Frame Generation (`nvidia-vfx`), réencode en NVENC (H.264) et sert le
  résultat en MPEG-TS sur `http://127.0.0.1:<port>/stream.ts`, que le lecteur lit comme une
  chaîne. La qualité (LOW, MEDIUM, HIGH) est choisie selon le débit d'images à produire.
- L'URL de la chaîne (avec les identifiants) passe par l'entrée standard, jamais par la ligne de
  commande. Le moteur s'arrête quand plus personne ne lit son flux.
- Installation (une fois, ~4 Go, carte NVIDIA RTX) : Python 3.11
  (`winget install --id Python.Python.3.11 -e --scope user`), puis `vfg\setup.cmd`, qui crée
  `%LOCALAPPDATA%\Zapp\vfg-venv` avec PyTorch CUDA, `nvidia-vfx` (licence propriétaire NVIDIA) et
  PyAV. Sans cet environnement, le menu n'apparaît pas. `ZAPP_VFG_PYTHON` permet d'utiliser un
  autre Python.

Mesuré sur RTX 5090 avec une chaîne 1080p50 : ×2 donne 100 i/s, ×4 200 i/s, sans image perdue ;
activation en ~3 s.

## Diagnostic des saccades

`electron perf.cjs` mesure 20 secondes de lecture réelle et échoue si la vidéo ne progresse
pas, si elle attend des données après le démarrage ou si plus de 2 % des images sont perdues.
Le rapport `metrics.json` ne contient ni URL ni identifiants. Ce contrôle nécessite une source
accessible ; une erreur fournisseur doit être distinguée d'une régression de fluidité.

Définir `ZAPP_DIAG_PROFILE` vers une **copie isolée** du profil Windows, comprenant
`Local Storage`, `Local State` et `secrets.json`. `Local State` est nécessaire au déchiffrement
des identifiants. Conserver cette copie hors Git et la supprimer après le diagnostic.
Arrêter la lecture dans les autres instances pour éviter les limites de connexions du fournisseur.

Par défaut, le diagnostic utilise le build UI local et la dernière chaîne enregistrée.
`ZAPP_DIAG_BUILD` peut désigner le `main.cjs` d'un `app.asar` pour comparer un ancien build ;
`ZAPP_DIAG_CHANNEL` permet de sélectionner un numéro de chaîne précis.
