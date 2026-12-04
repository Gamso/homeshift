# Plannings

[← Documentation](../../README.fr.md#documentation) · [English](../en/schedulers.md)

HomeShift programme les climates avec [ha-chauffage](https://github.com/armellarcier/ha-chauffage) : selon le [mode du jour](day-modes.md) et le mode thermostat, il choisit le planning ha-chauffage qui tourne, sans aucune automatisation à écrire. ha-chauffage garde les semaines, applique les créneaux, gère les changements faits à la main, et dessine les semaines sur la [carte](card.md#plannings).

HomeShift peut aussi allumer et éteindre n'importe quel interrupteur selon le mode du jour : éclairage, simulation de présence, un planning Scheduler… (voir [Interrupteurs par mode du jour](#interrupteurs-par-mode-du-jour)).

## ha-chauffage en bref

Dans ha-chauffage, un **planning** contient une semaine pour chaque thermostat, et un seul planning tourne à la fois pour toute la maison. Chaque créneau demande un préréglage (*Confort*, *Éco*…) et, sur un climatiseur, un mode HVAC (*Chauffe*, *Clim*, *Éteint*…), le ventilateur et les volets. Installez-le depuis HACS, ajoutez l'intégration **Chauffage**, puis cochez dans son panneau les thermostats qu'il programme. Sa [documentation](https://github.com/armellarcier/ha-chauffage/blob/main/README.fr.md) dit le reste.

Créez un planning par situation, par exemple *Maison hiver*, *Maison été*, *Travail hiver*, *Travail été*… Un planning d'été met les créneaux du climatiseur en *Clim*, et ceux des radiateurs en *Éteint*.

## Plannings par mode du jour

Dans **Configurer → Plannings ha-chauffage**, choisissez pour chaque mode du jour le planning ha-chauffage de chaque mode thermostat :

| Mode du jour | Chauffage | Climatisation | Ventilation |
| --- | --- | --- | --- |
| Maison | *Maison hiver* | *Maison été* | |
| Travail | *Travail hiver* | *Travail été* | |
| Télétravail | *Télétravail hiver* | *Télétravail été* | |
| Absence | *Absence hiver* | *Absence été* | |

Quand le mode du jour ou le mode thermostat change, HomeShift active le planning de la case (`chauffage.activate_schedule`). Une case vide garde le planning actif. Le tableau est enregistré par **clé** de mode et par **identifiant stable** de planning : renommer un mode ou un planning le conserve.

`homeshift.refresh_schedulers` réapplique le tableau à la demande.

### Règles d'activation

ha-chauffage sait aussi changer de planning tout seul, avec ses **règles d'activation** (Tempo d'EDF, un calendrier…). HomeShift lit déjà vos calendriers : laissez ha-chauffage sans règles, sinon les deux choisiraient le planning tour à tour. La page le signale quand ha-chauffage a des règles, et HomeShift l'écrit dans le journal.

## Mode thermostat

`select.homeshift_thermostat_mode` (`Eteint`, `Chauffage`, `Climatisation`, `Ventilation` par défaut sur une installation française) choisit la colonne du tableau.

**Éteint** n'a pas de colonne : il n'y a rien à programmer. HomeShift **suspend** chaque thermostat programmé par ha-chauffage (son interrupteur **Pilotage** éteint), puis éteint son climate. ha-chauffage garde les semaines. En sortant d'**Éteint**, HomeShift active le planning du nouveau mode, puis reprend les thermostats qu'il avait suspendus : ha-chauffage remet chacun sur son créneau tout de suite. Un thermostat que vous avez suspendu vous-même dans ha-chauffage reste suspendu.

## Interrupteurs par mode du jour

Dans **Configurer → Interrupteurs par mode du jour**, associez des interrupteurs à chaque mode du jour. Quand le mode change :

- les interrupteurs du **mode en cours** sont **allumés**,
- ceux de **tous les autres modes** sont **éteints**.

Les associations sont enregistrées par **clé** de mode (`home`, `work`, ...). Un interrupteur qui ne répond pas est signalé dans le journal et n'empêche pas les autres.

Un planning Scheduler qui règle la température, le préréglage ou le mode HVAC d'un climate **n'est pas touché** : ha-chauffage programme les climates, et les deux se contrediraient. La page nomme ces plannings, et une réparation les liste. Un planning Scheduler qui ne règle que les volets ou le ventilateur est toujours piloté.

## Venir de Scheduler

Jusqu'à la 2.2, HomeShift pilotait les plannings [Scheduler](https://github.com/nielsfaber/scheduler-component), reconnus à leurs étiquettes. À partir de la 3.0 :

1. Installez ha-chauffage, et créez un planning par mode du jour et par saison. Recréez-y les semaines de vos plannings Scheduler : un préréglage par créneau, et sur un climatiseur son mode HVAC et ses volets (*Plus de réglages* dans un créneau).
2. Dans **Configurer → Plannings ha-chauffage**, remplissez le tableau.
3. Dans **Configurer → Interrupteurs par mode du jour**, retirez les plannings Scheduler qui pilotent un climate (la réparation les nomme), puis éteignez-les ou supprimez-les dans Scheduler.

Les étiquettes ne sont plus lues. Jusqu'à l'étape 3, HomeShift laisse ces plannings tels quels : un planning resté allumé continue de tourner.
