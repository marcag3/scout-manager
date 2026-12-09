# Réception automatique des factures par courriel

Statut : en production depuis le 2026-11-29 (boîte `factures188e@gmail.com`, Mistral Medium). Premier vrai courriel lu correctement, sauf le projet.

## But

Un chef envoie une facture (PDF ou photo) à une adresse dédiée. Une Purchase Invoice
**brouillon** est créée dans ERPNext avec la pièce jointe, le fournisseur (le chef à
rembourser, pas le magasin), les montants,
le projet et le centre de coût (unité). S'il manque une information, le chef reçoit une
question par courriel dans le même fil. Le trésorier relit le brouillon puis le soumet.

Tout se fait dans l'app `scout_manager`, sans service séparé.

## Flux

```
courriel → Email Account "Factures" → Scout Invoice Intake (Reçu)
        → tâche de fond : extraction (Claude, vision)
        → manque projet / unité ?  ── oui → réponse courriel → En attente d'info
        │                                                  ↑ réponse du chef (même fil)
        └─ non → Purchase Invoice brouillon + pièce jointe → Créé
```

## Morceaux

### Doctype `Scout Invoice Intake`

Il conserve l'état et tout le fil de courriels. Il est configuré comme cible
`append_to` de l'Email Account : Frappe y rattache alors chaque courriel entrant, et les
réponses du chef reviennent sur le même document (par les en-têtes de réponse, ou à défaut
par le suffixe `(#FACT-IN-…)` du sujet). Le doctype ne déclare volontairement pas de
`subject_field` : sinon Frappe rattacherait une nouvelle facture au même sujet (« Facture »)
à une ancienne fiche du même chef.

| Champ | Rôle |
|---|---|
| `status` | Received, Awaiting Info, Needs Review, Created, Rejected, Error |
| `sender`, `subject` | champs utilisés par `append_to` |
| `submitted_by` | Supplier (le chef) reconnu à partir de l'adresse de l'expéditeur |
| `invoice_file` | pièce jointe retenue |
| `extracted_json` | sortie brute du modèle, pour l'audit |
| `supplier` | le chef à rembourser, repris de `submitted_by` ; le trésorier peut le changer |
| `bill_no`, `bill_date`, `grand_total`, `gst_amount`, `qst_amount` | valeurs extraites |
| `supplier_name_raw`, `supplier_tax_id_raw` | magasin tel qu'imprimé sur le reçu |
| `original_sender` | adresse du message transféré, quand l'expéditeur est une adresse de transfert |
| `project`, `cost_center` | contexte (extrait, déduit ou demandé) ; le projet est obligatoire |
| `project_to_create` | projet nommé par le chef mais pas encore créé dans ERPNext |
| `missing_fields` | ce qui reste à demander |
| `follow_up_count` | nombre de relances, plafonné à 2 |
| `purchase_invoice` | lien vers le brouillon créé |
| `error` | dernière erreur |

### Expéditeurs autorisés

Le fournisseur d'une facture est le chef à qui on rembourse la dépense, pas le magasin.
L'expéditeur est donc reconnu par les **Suppliers** existants : l'adresse doit être sur un
**Contact** lié au Supplier, ou dans le champ courriel du Supplier, et le Supplier doit être
actif. Un courriel venant d'une adresse inconnue passe à **Rejeté**, sans réponse (pour ne pas
nourrir le spam). Une adresse partagée par plusieurs Suppliers passe au trésorier
(**Needs Review**), qui choisit le fournisseur.

Sans unité dans les courriels, le centre de coût par défaut est celui du **Supplier Group**
du chef (`custom_centre_de_cout`).

**Transferts** : les adresses du réglage *Forwarding Addresses* (par exemple la boîte du
groupe) ne sont pas des chefs. Pour elles, le chef est l'adresse de la première ligne
« De : » / « From: » sous l'en-tête du message transféré (Gmail, Outlook, Apple Mail), gardée
dans `original_sender`. Les questions et confirmations vont quand même à l'adresse qui a
transféré. Un transfert dont l'adresse d'origine n'est pas connue va au trésorier.
Types acceptés : PDF, JPG, PNG, WebP, GIF (ce que Claude lit ; pas de HEIC). Taille plafonnée
(10 Mo par défaut), 5 fichiers au plus. Les images de moins de 20 Ko sont ignorées : ce sont
presque toujours des logos de signature.

### Extraction

- Le champ *Model* des réglages pointe vers un **Flow Model** (Frappe, `/desk/flow`), qui
  donne le fournisseur, le modèle et la clé. Deux fournisseurs sont pris en charge, chacun
  appelé avec son propre SDK :
  - **Anthropic** (par exemple `anthropic/claude-opus-5-5`) : sortie JSON stricte, repli automatique sur un
    autre modèle si Claude refuse de lire.
  - **Mistral** (par exemple `mistral/mistral-medium-latest`, le meilleur de l'essai du
    2026-11-28) : PDF envoyé en `document_url`, photos en
    `image_url`, sortie `json_schema` stricte (sans les `format` de chaînes, que Mistral
    ne documente pas).
  - Même prompt, même schéma, et la réponse est revérifiée dans le code (clés, types)
    quel que soit le fournisseur.
- Le prompt reçoit la date de réception du courriel, pour trancher les dates ambiguës des
  reçus (`26/10/29`, `11/06/26`).
- Le prompt fournit la liste des projets actifs et des centres de coût
  (`get_unit_cost_centers`), pour que le modèle choisisse **parmi les valeurs
  existantes**. Chaque valeur renvoyée est revalidée côté serveur.
- Chaque projet et chaque unité peuvent porter des **mots-clés pour les factures** (champ
  `custom_mots_cles` sur Project et Cost Center, par exemple « matériel de réunion » ou
  « castors »). Ils sont envoyés avec le
  projet : les mots du chef qui en reprennent un choisissent ce projet. Avec une dizaine de
  projets, une liste dans le prompt suffit ; des embeddings n'auraient de sens qu'avec des
  centaines de projets.
- Le texte de la facture et du courriel est traité comme une donnée, jamais comme une
  instruction. Le modèle ne fait qu'extraire ; aucune action ne dépend de son texte
  libre.
- Les clés API se saisissent dans Flow (**Flow Provider**, ou directement sur le **Flow
  Model**), stockées chiffrées, jamais dans le dépôt ni dans `site_config.json`.
- Les paquets `anthropic` et `mistralai` sont dans les `dependencies` de `pyproject.toml`.

### Questions au chef

`frappe.sendmail` avec `reference_doctype` et `reference_name` pour que la réponse reste
dans le fil. Questions à choix numérotés (« 1. Camp d'hiver  2. Financement … »).

Chaque courriel au chef dit dans quelle unité et quel projet la facture est classée, et
l'invite à répondre avec le bon s'il est faux. La réponse la plus récente l'emporte. Après la
création de la Purchase Invoice, une correction déplace le brouillon vers la nouvelle unité ou
le nouveau projet ; une fois la facture soumise, le trésorier est avisé à la place.

Chaque dépense a un projet. Si le chef nomme un projet absent de la liste, la fiche passe
à **Needs Review** avec ce nom (`project_to_create`) : le trésorier crée le projet, le
choisit sur la fiche, puis crée la facture.
La réponse est interprétée par le modèle, puis validée contre la liste. Après 2 relances
sans réponse utilisable, la facture passe au trésorier.

### Création de la Purchase Invoice

- Toujours en **brouillon**, jamais soumise automatiquement.
- `bill_no` et `bill_date` viennent de la facture. Un doublon (même chef et
  même `bill_no`) bloque la création et est signalé.
- **Reçu partiel** : quand le chef écrit que seuls certains articles sont pour les scouts,
  ou que c'est marqué sur le reçu, la facture ne porte que sur ces articles : le total, la
  TPS, la TVQ et la description sont les leurs (taxes calculées par le modèle d'après les
  codes de taxe du reçu). Le total du reçu entier n'est pas gardé.
- **Plusieurs reçus dans un courriel** (sur des photos séparées ou côte à côte sur une même
  photo) : le chef est remboursé de tous en **une seule** Purchase Invoice. Le modèle lit
  chaque reçu à part (liste `receipts`), et le code les additionne : total, TPS et TVQ
  additionnés, date du dernier achat, numéros joints par « / », magasins joints par « , ».
  Chaque article garde son magasin (colonne *Store* de la fiche), repris dans la ligne de la
  facture. Un reçu dont le total n'a pas été lu laisse le total vide : la fiche passe au
  trésorier.
- **Un reçu par photo, date visible** : quand une photo montre plusieurs reçus, ou que la
  date d'un reçu ne se voit pas, le chef reçoit une demande de reprise avec les consignes
  (un reçu par photo, à l'endroit, en entier, date et total lisibles) au lieu que la fiche
  passe au trésorier. Le modèle dit sur quelle pièce jointe est chaque reçu (`attachment`).
  La demande vise toujours **toutes** les photos de la dépense : celles reçues après le
  courriel lu (`retake_after`) remplacent les précédentes, et en renvoyer moins qu'avant
  (`photos_before_retake`) fait passer la fiche au trésorier, pour qu'aucun reçu ne soit
  oublié. Seuls les fichiers lisibles comptent : un logo de signature ne remplace rien. Une
  réponse sans photo (la date écrite dans le courriel) garde les photos déjà reçues. Un PDF
  peut contenir plusieurs factures ; un reçu sans date sur un PDF passe au trésorier. Sans
  relance restante, ou quand le trésorier relance le traitement, la fiche passe au trésorier
  sans écrire au chef. Au-delà de 5 fichiers lisibles, seuls les 5 premiers sont lus et la
  fiche passe au trésorier.
- La description de la ligne est « magasin — articles », ou le magasin seul si les articles
  ne se lisent pas ; elle est reprise dans les remarques.
- **Taxes calculées par ERPNext** (quand les réglages ont un *Purchase Taxes and Charges
  Template*) : le modèle lit chaque article retenu avec son prix avant taxes et s'il est
  taxé sur le reçu (table `items` de la fiche). Chaque article devient une ligne de la
  Purchase Invoice, avec l'article générique non stocké. ERPNext applique le modèle de
  taxes ; les lignes non taxées reçoivent l'*Item Tax Template* « non taxable », qui met
  chaque compte du modèle à 0 %. Les lignes de taxes prennent le projet et le centre de coût
  de la facture. Si le total calculé s'écarte du total du reçu de plus de 0,05 $, la fiche
  passe au trésorier (articles mal lus) ; le bouton de création refuse aussi.
- Le modèle de taxes doit avoir **un compte par taxe** : ERPNext range les taux d'un
  article par compte, si bien que la TPS et la TVQ sur un même compte seraient toutes deux
  calculées au même taux (constaté en test : 7,80 $ au lieu de 7,60 $). Les réglages le
  refusent.
- Sans modèle de taxes : une seule ligne du total taxes incluses, sans lignes de taxes.
- Le projet et le centre de coût sont mis sur l'en-tête et sur chaque ligne.
- Le fichier est rattaché à la Purchase Invoice (`File` avec `attached_to_doctype`).

### Ce que fait le trésorier, selon le statut

Le statut avance tout seul ; il ne se change jamais à la main.

| Statut | Ce qui s'est passé | Quoi faire |
|---|---|---|
| Awaiting Info | le chef a reçu une question | rien : sa réponse relance la lecture |
| Rejected | adresse inconnue, aucune réponse envoyée | si c'est un chef : ajouter l'adresse à un Contact lié à son Supplier, puis **Relire** |
| Needs Review | il manque quelque chose que le chef ne peut pas donner (fournisseur, projet à créer, doublon, total…) | corriger les champs de la fiche, puis **Create Purchase Invoice** ; ou corriger la source (contact, projet) puis **Relire** |
| Error | la lecture a échoué | réessayée une fois après 30 min ; sinon **Relire** |
| Created | brouillon de Purchase Invoice créé | le relire et le soumettre |

### Tâches de fond

`frappe.enqueue` après l'insertion et après chaque réponse. La tâche est idempotente :
un courriel déjà lu n'est pas relu. Si `purchase_invoice` est déjà renseigné, seule une
correction d'unité ou de projet est appliquée.

## Tests

Le client du modèle est injecté, puis simulé dans les tests. Les cas couverts :
expéditeur inconnu, contexte complet, projet manquant puis réponse, doublon, réponse
inutilisable deux fois de suite.

## Décisions

1. **Fournisseur = le chef** (2026-11-29) : les magasins ne sont pas des Suppliers. Le
   Supplier vient de l'adresse de l'expéditeur ; le magasin reste sur la fiche
   (`supplier_name_raw`). Le doctype `Scout Invoice Sender` a été retiré.
2. **TPS/TVQ** (2026-11-29) : ERPNext calcule les taxes sur les lignes taxables. Tant que le
   groupe ne réclame pas la TPS/TVQ, le modèle de taxes pointe vers deux comptes de
   **dépense** (« TPS non récupérée », « TVQ non récupérée »), pas vers les comptes de
   taxes à recouvrer. Pour réclamer plus tard, on fait pointer le modèle vers
   `100301464RT0001 - TPS 5% - 188` et `1006141893TQ0001 - TVQ 9.975% - 188` ; les anciennes
   factures se reclassent par écriture de journal. Le chef est remboursé du total taxes
   incluses ; la réclamation se fait à part. `gst_amount` et `qst_amount` restent lus, comme
   contrôle.

## Mise en place

1. `bench --site <site> migrate` (crée les doctypes) et
   `bench pip install "anthropic>=2.14,<3" "mistralai>=3.9,<4"` si bench n'installe pas les
   dépendances tout seul.
2. Dans Flow > Configuration : un **Flow Provider** `mistral` (ou `anthropic`) avec sa clé,
   puis un **Flow Model** de ce fournisseur (par exemple `mistral-medium-latest`).
3. Créer la boîte dédiée et son **Email Account** : réception et envoi activés,
   *Append To* = `Scout Invoice Intake`.
4. Créer un article non stocké (par exemple « Dépense ») avec un compte de charge par défaut
   pour la compagnie.
5. **Scout Invoice Intake Settings** : Flow Model, Email Account, compagnie par défaut,
   article, puis cocher *Enabled*.
   Pour faire calculer les taxes : deux comptes de dépense (TPS, TVQ), un *Purchase Taxes and
   Charges Template* (TPS 5 %, TVQ 9,975 %, « On Net Total », un compte chacune) et un
   *Item Tax Template* qui met ces deux comptes à 0 %, choisis dans les réglages.
6. Pour chaque chef, son adresse sur un **Contact** lié à son **Supplier** (ou dans le champ
   courriel du Supplier).
7. Sur les projets et les unités, des **mots-clés pour les factures** au besoin.
8. Dans les réglages, *Forwarding Addresses* : la boîte du groupe si elle transfère des
   factures.

## Fichiers

- `scout_manager/scout_manager/invoice_intake/processor.py` : hook, machine à états, tâche
  quotidienne (sans réponse après 7 jours → Needs Review).
- `.../invoice_intake/extractor.py` : appel à Claude ou Mistral (sortie JSON stricte, repli automatique
  sur refus).
- `.../invoice_intake/messages.py` : courriels au chef, alertes au trésorier.
- `.../invoice_intake/purchase_invoice.py` : création du brouillon et des pièces jointes.
- Doctypes `Scout Invoice Intake`, `Scout Invoice Intake Settings`.

## Essai réel du 2026-11-28 (Mistral, 5 photos de reçus)

Reçus : Jeff le boulanger, Poulet Royal, Maxi, Buffalo West Wings, Walmart. Valeurs lues
comparées à l'œil avec les photos. Script : `invoice_intake/evaluate.py` (`read_folder`).

| Modèle | Totaux justes | Dates justes | TPS/TVQ justes | Remarques |
|---|---|---|---|---|
| `mistral-small-latest` | 4/5 | 2/5 | 3/5 | Jeff le boulanger rejeté (« pas une facture ») ; taxes inventées sur Maxi |
| `mistral-medium-latest`, prompt v1 | 5/5 | 3/5 | 3/5 | dates ambiguës mal lues ; TPS de Poulet Royal fausse |
| `mistral-medium-latest`, prompt v2 | 5/5 | 5/5 | 5/5 | numéro et description du reçu Walmart faux (pub du concours) |
| `mistral-medium-latest`, prompt v3 (projet obligatoire, réécrit) | 5/5 | 5/5 | 3/5 | aucun projet deviné ; TPS/TVQ de Jeff non lues, TPS de Poulet Royal fausse ; numéro Walmart = code d'article |

Les prompts ont été ajustés sur ces mêmes reçus : les résultats sont donc optimistes. La TPS/TVQ
varie d'un essai à l'autre ; les totaux et les dates sont restés justes sur les trois derniers essais. À refaire
sur d'autres factures avant de se fier aux chiffres. Claude n'a pas été essayé (pas de clé).

## Comparaison à l'aveugle du 2026-12-08 (13 courriels, 16 reçus)

Cas : les 5 reçus de l'essai du 2026-11-28, 6 factures de la prod tirées au hasard, le
courriel de Maïgan (deux photos, dont une avec deux reçus côte à côte) et cette photo seule.
Valeurs exactes saisies par mag sur les photos avant de voir les lectures ; pointage par
script (`evaluate.run_cases`, `evaluate.score_cases`). Même prompt pour les trois lecteurs.

| Lecteur | Factures justes | Reçus trouvés | Totaux | TPS | TVQ | Dates | Articles cohérents |
|---|---|---|---|---|---|---|---|
| `mistral-medium-latest` | 11/13 | 15/16 | 14 | 8 | 7 | 14 | 5 |
| Mistral OCR puis `mistral-medium-latest` | 12/13 | 15/16 | 15 | 13 | 14 | 9 | 9 |
| `mistral-large-latest` (limite de réponse relevée à 16 000 jetons) | 10/13 | 10/16 | 10 | 9 | 9 | 9 | 9 |
| `mistral-large-latest`, `reasoning_effort: low`, 32 000 jetons (2026-12-09) | 10/13 | 14/16 | 10 | 9 | 9 | 12 | 11 |
| `claude-sonnet-5-5` | 12/13 | 15/16 | 15 | 14 | 14 | 14 | 12 |
| `claude-opus-5-5` | 13/13 | 16/16 | 16 | 15 | 15 | 14 | 15 |
| `claude-opus-5-5`, `effort: low` (2026-12-09) | 13/13 | 16/16 | 16 | 15 | 15 | 14 | 15 |

« Articles cohérents » : les articles plus les taxes donnent le total, ce qu'il faut pour
qu'ERPNext crée la facture sans le trésorier. Un seul passage par lecteur, sur peu de cas :
les écarts de quelques points ne sont pas significatifs, celui des articles cohérents l'est.
Mistral Large n'a pas fini 3 courriels (réponse coupée même à 16 000 jetons, dont les deux de
Maïgan) et prend de 30 à 120 s par courriel.

Opus en `effort: low` (Extra Params du Flow Model : `{"effort": "low"}`) lit exactement comme en
`medium` (défaut) et répond en 6 s en moyenne au lieu de 10. Coût mesuré : 0,45 $ pour les 13
courriels, soit environ 0,035 $ par courriel. L'entrée en fait les trois quarts : 86 000 jetons en
entrée contre 5 000 en sortie. Une photo de téléphone de 12 Mpx coûte environ 5 000 jetons, une
image de 1024 × 768 environ 1 300, et le prompt avec les listes environ 3 000.

Photos réduites à 1568 px sur le grand côté (essai du 2026-12-09, `low`, code retiré) : une
photo de 12 Mpx passe de 5 000 à 2 600 jetons, et les 13 courriels coûtent 0,36 $ au lieu de 0,45 $.
Totaux, taxes et dates restent justes, mais sur le long reçu du Marché Tradition (photo de
2160 × 3840), 5 prix d'articles sur 16 sont mal lus : les articles ne donnent plus le total
(articles cohérents 14 au lieu de 15). On garde les photos en taille réelle.

La réflexion de Mistral Large ne se coupe pas (vérifié le 2026-12-09) : `mistral-large-latest`
est `mistral-large-4`, un modèle à réflexion, et l'API refuse `reasoning_effort: "none"`
(valeurs acceptées : `low`, `medium`, `high`). Aucune version de Large sans réflexion n'est
encore offerte. Les Extra Params du Flow Model (JSON) sont passés à l'appel Mistral (`max_tokens`,
`temperature`, `reasoning_effort`, … ; une autre clé est refusée, et Claude ne prend que
`effort`). Sans eux, Mistral a 16 000 jetons de réponse, comme Claude.
`{"reasoning_effort": "low", "max_tokens": 32000}` y raccourcit la réflexion et relève la limite.
Avec ce réglage, Large finit les 13 cas (de 13 à 136 s par courriel), mais lit mal les
montants : 10 totaux justes sur 14 reçus trouvés, moins que Medium et que Medium avec OCR.
