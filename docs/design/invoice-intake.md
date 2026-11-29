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
- Chaque projet peut porter des **mots-clés pour les factures** (champ `custom_mots_cles`
  sur Project, par exemple « matériel de réunion, réunions »). Ils sont envoyés avec le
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
- Une ligne avec un article générique non stocké. Le projet et le centre de coût sont
  mis sur l'en-tête ; les hooks existants (`sync_header_dimensions_to_items`) les
  propagent aux lignes.
- Le fichier est rattaché à la Purchase Invoice (`File` avec `attached_to_doctype`).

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
2. **TPS/TVQ** : pour l'instant, le total taxes incluses va entièrement en dépense. La
   TPS et la TVQ sont quand même extraites et conservées sur la fiche (`gst_amount`,
   `qst_amount`) pour qu'on puisse passer plus tard à des lignes de taxes séparées (un
   modèle Purchase Taxes and Charges) sans retoucher l'extraction.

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
6. Pour chaque chef, son adresse sur un **Contact** lié à son **Supplier** (ou dans le champ
   courriel du Supplier).
7. Sur les projets, des **mots-clés pour les factures** au besoin.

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
