'use strict';

// Constantes et état global de l'application
const INTERVALLE_PROJETS_MS = 5000;
const HASH_VUE_ENSEMBLE = '#vue-ensemble';
const STATUTS_FIN = new Set(['termine', 'echec', 'stoppe']);

const etat = {
  projets: [],
  projetActif: null,
  vueEnsemble: false,
  snapshotVueEnsemble: null,
  sourceFlux: null,
  agents: new Map(),
  ordreAgent: 0,
  tokensParModele: new Map(),
  timeline: [],
  controle: { etat: 'marche', messages: [], validations: [], questions: [] },
  agentSelectionne: null,
  selectionManuelle: false,
  dernierAgentRendu: null,
  nbEvenementsRendus: 0,
  renduPlanifie: false,
  reseauErreurFetch: false,
  reseauErreurSse: false,
};

// Références DOM
const dom = {
  btnMarque: document.getElementById('btn-marque'),
  btnVueEnsemble: document.getElementById('btn-vue-ensemble'),
  listeOnglets: document.getElementById('liste-onglets'),
  btnNouveauProjet: document.getElementById('btn-nouveau-projet'),
  indicateurReseau: document.getElementById('indicateur-reseau'),
  etatVide: document.getElementById('etat-vide'),
  vueEnsemble: document.getElementById('vue-ensemble'),
  vueEnsembleCompte: document.getElementById('vue-ensemble-compte'),
  grilleProjets: document.getElementById('grille-projets'),
  vueProjet: document.getElementById('vue-projet'),
  etatControle: document.getElementById('etat-controle'),
  btnPauseReprendre: document.getElementById('btn-pause-reprendre'),
  btnStop: document.getElementById('btn-stop'),
  totauxTokens: document.getElementById('totaux-tokens'),
  bandeauValidations: document.getElementById('bandeau-validations'),
  listeValidations: document.getElementById('liste-validations'),
  bandeauQuestions: document.getElementById('bandeau-questions'),
  listeQuestions: document.getElementById('liste-questions'),
  arbreAgents: document.getElementById('arbre-agents'),
  btnToutDeplier: document.getElementById('btn-tout-deplier'),
  btnToutReplier: document.getElementById('btn-tout-replier'),
  agentPastille: document.getElementById('agent-pastille'),
  agentNom: document.getElementById('agent-nom'),
  agentRole: document.getElementById('agent-role'),
  agentModele: document.getElementById('agent-modele'),
  agentStatut: document.getElementById('agent-statut'),
  agentTokens: document.getElementById('agent-tokens'),
  btnVoirRapport: document.getElementById('btn-voir-rapport'),
  agentTache: document.getElementById('agent-tache'),
  filEvenements: document.getElementById('fil-evenements'),
  timelineDroite: document.getElementById('timeline-droite'),
  formMessage: document.getElementById('form-message'),
  champMessage: document.getElementById('champ-message'),
  listeMessages: document.getElementById('liste-messages'),
  dialogueNouveau: document.getElementById('dialogue-nouveau'),
  formNouveauProjet: document.getElementById('form-nouveau-projet'),
  nouveauNom: document.getElementById('nouveau-nom'),
  nouveauObjectif: document.getElementById('nouveau-objectif'),
  nouveauErreur: document.getElementById('nouveau-erreur'),
  btnAnnulerNouveau: document.getElementById('btn-annuler-nouveau'),
  dialogueRapport: document.getElementById('dialogue-rapport'),
  titreRapport: document.getElementById('titre-rapport'),
  contenuRapport: document.getElementById('contenu-rapport'),
  btnFermerRapport: document.getElementById('btn-fermer-rapport'),
};

// --- Utilitaires ---

function creerEl(tag, classe, texte) {
  const el = document.createElement(tag);
  if (classe) {
    el.className = classe;
  }
  if (texte !== undefined && texte !== null) {
    el.textContent = String(texte);
  }
  return el;
}

function creerPastille(statut) {
  const span = creerEl('span', 'pastille');
  if (statut) {
    span.dataset.statut = statut;
  }
  return span;
}

function formaterHeure(iso) {
  if (!iso) {
    return '';
  }
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) {
    return '';
  }
  return d.toLocaleTimeString('fr-FR', {
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
  });
}

function formaterTokens(n) {
  const val = Number(n) || 0;
  if (val >= 1000000) {
    return (val / 1000000).toFixed(1).replace('.', ',') + 'M';
  }
  if (val >= 1000) {
    return (val / 1000).toFixed(1).replace('.', ',') + 'k';
  }
  return String(val);
}

function tronquer(texte, max) {
  const s = String(texte || '').replace(/\s+/g, ' ').trim();
  if (s.length <= max) {
    return s;
  }
  return s.slice(0, max - 1) + '…';
}

function lireProjetDepuisHash() {
  const brut = window.location.hash.replace(/^#/, '');
  if (!brut || brut === 'vue-ensemble') {
    return null;
  }
  try {
    return decodeURIComponent(brut);
  } catch {
    return brut;
  }
}

function estHashVueEnsemble() {
  return window.location.hash === HASH_VUE_ENSEMBLE;
}

function formaterDateRelative(iso) {
  if (!iso) {
    return '—';
  }
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) {
    return '';
  }
  const maintenant = new Date();
  const diffMs = maintenant.getTime() - d.getTime();
  if (diffMs >= 0) {
    if (diffMs < 60000) {
      return 'à l’instant';
    }
    if (diffMs < 3600000) {
      return 'il y a ' + Math.floor(diffMs / 60000) + ' min';
    }
    if (d.toDateString() === maintenant.toDateString()) {
      return 'il y a ' + Math.floor(diffMs / 3600000) + ' h';
    }
    const hier = new Date(maintenant);
    hier.setDate(maintenant.getDate() - 1);
    if (d.toDateString() === hier.toDateString()) {
      return 'hier';
    }
  }
  const options = { day: 'numeric', month: 'short' };
  if (d.getFullYear() !== maintenant.getFullYear()) {
    options.year = 'numeric';
  }
  return d.toLocaleDateString('fr-FR', options);
}

function statutProjetLisible(p) {
  if (p.en_cours) {
    return { statutCss: 'actif', libelle: 'en cours' };
  }
  switch (p.etat) {
    case 'termine':
      return { statutCss: 'termine', libelle: 'terminé' };
    case 'echec':
      return { statutCss: 'echec', libelle: 'en échec' };
    case 'bloque':
      return { statutCss: 'bloque', libelle: 'bloqué' };
    case 'stoppe':
      return { statutCss: 'stoppe', libelle: 'arrêté' };
    case 'en_attente':
      return { statutCss: 'en_attente', libelle: 'en attente' };
    default:
      return { statutCss: '', libelle: 'inactif' };
  }
}

function majIndicateurReseau() {
  const deconnecte = etat.reseauErreurFetch || etat.reseauErreurSse;
  dom.indicateurReseau.classList.toggle('cache', !deconnecte);
}

// --- Appels API ---

async function apiPost(url, corps) {
  const res = await fetch(url, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      'X-Equipe': '1',
    },
    body: JSON.stringify(corps),
  });
  let donnees = null;
  const type = res.headers.get('content-type') || '';
  if (type.includes('application/json')) {
    donnees = await res.json().catch(() => null);
  }
  if (!res.ok) {
    const err = new Error(
      (donnees && (donnees.erreur || donnees.detail || donnees.message)) ||
        'Erreur HTTP ' + res.status
    );
    err.status = res.status;
    throw err;
  }
  return donnees;
}

async function chargerProjets() {
  try {
    const res = await fetch('/api/projets', { cache: 'no-store' });
    if (!res.ok) {
      throw new Error('HTTP ' + res.status);
    }
    const liste = await res.json();
    etat.projets = Array.isArray(liste) ? liste : [];
    etat.reseauErreurFetch = false;
    majIndicateurReseau();
    rendreOnglets();
    if (etat.vueEnsemble) {
      rendreVueEnsemble();
    }

    // Si aucun projet n'est encore ouvert (et hors vue d'ensemble), sélectionner celui de l'URL ou le premier
    if (!etat.projetActif && !etat.vueEnsemble && etat.projets.length > 0) {
      const depuisHash = lireProjetDepuisHash();
      const cible =
        depuisHash && etat.projets.some((p) => p.nom === depuisHash)
          ? depuisHash
          : etat.projets[0].nom;
      ouvrirProjet(cible, false);
    }
  } catch {
    etat.reseauErreurFetch = true;
    majIndicateurReseau();
  }
}

// --- Gestion du projet actif et du flux SSE ---

function reinitialiserEtatProjet() {
  etat.agents = new Map();
  etat.ordreAgent = 0;
  etat.tokensParModele = new Map();
  etat.timeline = [];
  etat.controle = { etat: 'marche', messages: [], validations: [], questions: [] };
  etat.agentSelectionne = null;
  etat.selectionManuelle = false;
  etat.dernierAgentRendu = null;
  etat.nbEvenementsRendus = 0;
}

function fermerFlux() {
  if (etat.sourceFlux) {
    etat.sourceFlux.close();
    etat.sourceFlux = null;
  }
  etat.reseauErreurSse = false;
  majIndicateurReseau();
}

function ouvrirVueEnsemble(majHash = true) {
  fermerFlux();
  reinitialiserEtatProjet();
  etat.projetActif = null;
  etat.vueEnsemble = true;

  if (majHash && window.location.hash !== HASH_VUE_ENSEMBLE) {
    window.location.hash = HASH_VUE_ENSEMBLE;
  }

  dom.etatVide.classList.add('cache');
  dom.vueProjet.classList.add('cache');
  dom.vueEnsemble.classList.remove('cache');

  rendreOnglets();
  rendreVueEnsemble(true);
}

function ouvrirProjet(nom, majHash = true) {
  if (!nom) {
    return;
  }
  if (!etat.vueEnsemble && etat.projetActif === nom && etat.sourceFlux) {
    return;
  }

  fermerFlux();
  reinitialiserEtatProjet();
  etat.vueEnsemble = false;
  etat.projetActif = nom;

  if (majHash) {
    const nouveauHash = '#' + encodeURIComponent(nom);
    if (window.location.hash !== nouveauHash) {
      window.location.hash = nouveauHash;
    }
  } else if (!window.location.hash) {
    window.history.replaceState(null, '', '#' + encodeURIComponent(nom));
  }

  dom.etatVide.classList.add('cache');
  dom.vueEnsemble.classList.add('cache');
  dom.vueProjet.classList.remove('cache');

  rendreOnglets();
  rendreTout();

  const urlFlux = '/api/projets/' + encodeURIComponent(nom) + '/flux';
  const es = new EventSource(urlFlux);
  etat.sourceFlux = es;

  es.onopen = () => {
    if (etat.sourceFlux !== es) {
      return;
    }
    etat.reseauErreurSse = false;
    majIndicateurReseau();
  };

  es.onerror = () => {
    if (etat.sourceFlux !== es) {
      return;
    }
    // EventSource se reconnecte tout seul : on affiche juste l'indicateur
    etat.reseauErreurSse = true;
    majIndicateurReseau();
  };

  es.addEventListener('evenement', (e) => {
    if (etat.sourceFlux !== es) {
      return;
    }
    etat.reseauErreurSse = false;
    majIndicateurReseau();
    try {
      const ev = JSON.parse(e.data);
      traiterEvenement(ev);
    } catch {
      // Ignorer un message malformé
    }
  });

  es.addEventListener('controle', (e) => {
    if (etat.sourceFlux !== es) {
      return;
    }
    etat.reseauErreurSse = false;
    majIndicateurReseau();
    try {
      const ctrl = JSON.parse(e.data);
      appliquerControle(ctrl);
    } catch {
      // Ignorer un message malformé
    }
  });
}

// --- Mise à jour de l'état en mémoire ---

function traiterEvenement(ev) {
  if (!ev || !ev.agent) {
    return;
  }

  let agent = etat.agents.get(ev.agent);
  const estNouveau = !agent;

  if (estNouveau) {
    agent = {
      nom: ev.agent,
      parent: ev.parent || '',
      tache: ev.tache || '',
      role: ev.role || '',
      modele: ev.modele || '',
      statut: ev.statut || '',
      tokensEntree: null,
      tokensSortie: null,
      cacheLu: null,
      rapport: null,
      evenements: [],
      ordre: etat.ordreAgent++,
    };
    etat.agents.set(ev.agent, agent);

    // Première apparition avec un parent : délégation dans la timeline
    if (agent.parent) {
      etat.timeline.push({
        genre: 'delegation',
        agent: agent.nom,
        parent: agent.parent,
        horodatage: ev.horodatage,
        titre: agent.parent + ' → ' + agent.nom,
        detail: tronquer(agent.tache, 100),
      });
    }

    // Sélection par défaut : agent racine (parent === '')
    if (!etat.selectionManuelle) {
      if (agent.parent === '' || etat.agentSelectionne === null) {
        etat.agentSelectionne = agent.nom;
      }
    }
  } else {
    // Équipe permanente : un agent existant reçoit une nouvelle tâche → visible dans la timeline
    if (ev.message === 'démarrage' && (ev.parent || agent.parent)) {
      etat.timeline.push({
        genre: 'delegation',
        agent: agent.nom,
        parent: ev.parent || agent.parent,
        horodatage: ev.horodatage,
        titre: (ev.parent || agent.parent) + ' → ' + agent.nom + ' (nouvelle tâche)',
        detail: tronquer(ev.tache || '', 100),
      });
    }
    if (ev.parent && !agent.parent) {
      agent.parent = ev.parent;
    }
    if (ev.tache) {
      agent.tache = ev.tache;
    }
    if (ev.role) {
      agent.role = ev.role;
    }
    if (ev.modele) {
      agent.modele = ev.modele;
    }
    if (ev.statut) {
      agent.statut = ev.statut;
    }
  }

  if (ev.rapport) {
    agent.rapport = ev.rapport;
  }

  // Les tokens d'un agent sont ceux de son événement de fin
  if (STATUTS_FIN.has(ev.statut)) {
    const entree = Number(ev.tokens_entree) || 0;
    const sortie = Number(ev.tokens_sortie) || 0;
    agent.tokensEntree = entree;
    agent.tokensSortie = sortie;
    if (ev.cache_lu !== undefined && ev.cache_lu !== null) {
      agent.cacheLu = Number(ev.cache_lu) || 0;
    }
    const cleModele = ev.modele || agent.modele || 'autre';
    const cumul = etat.tokensParModele.get(cleModele) || { entree: 0, sortie: 0 };
    cumul.entree += entree;
    cumul.sortie += sortie;
    etat.tokensParModele.set(cleModele, cumul);
  }

  agent.evenements.push(ev);

  // Escalades et validations dans la timeline de droite
  if (ev.statut === 'escalade') {
    etat.timeline.push({
      genre: 'escalade',
      agent: agent.nom,
      horodatage: ev.horodatage,
      titre: 'Escalade · ' + agent.nom,
      detail: tronquer(ev.message || ev.modele || '', 100),
    });
  }

  if (ev.type === 'question' && ev.statut === 'en_attente') {
    etat.timeline.push({
      genre: 'validation',
      agent: agent.nom,
      horodatage: ev.horodatage,
      titre: 'Question · ' + agent.nom,
      detail: tronquer(ev.message || '', 100),
    });
  }

  if (ev.type === 'validation') {
    etat.timeline.push({
      genre: 'validation',
      agent: agent.nom,
      horodatage: ev.horodatage,
      titre: 'Validation · ' + (ev.sujet || agent.nom),
      detail: tronquer(ev.message || '', 100),
    });
  }

  planifierRendu();
}

function appliquerControle(ctrl) {
  if (!ctrl || typeof ctrl !== 'object') {
    return;
  }
  etat.controle = {
    etat: ctrl.etat || 'marche',
    messages: Array.isArray(ctrl.messages) ? ctrl.messages : [],
    validations: Array.isArray(ctrl.validations) ? ctrl.validations : [],
    questions: Array.isArray(ctrl.questions) ? ctrl.questions : [],
  };
  rendreBarreControle();
  rendreValidations();
  rendreQuestions();
  rendreMessages();
  majIndicateurTravail();
}

function selectionnerAgent(nom, manuelle = true) {
  if (!etat.agents.has(nom)) {
    return;
  }
  etat.agentSelectionne = nom;
  if (manuelle) {
    etat.selectionManuelle = true;
  }
  rendreArbre();
  rendrePanneauCentral();
  majChampMessage();
}

function planifierRendu() {
  if (etat.renduPlanifie) {
    return;
  }
  etat.renduPlanifie = true;
  window.requestAnimationFrame(() => {
    etat.renduPlanifie = false;
    rendreTotauxTokens();
    rendreArbre();
    rendrePanneauCentral();
    rendreTimeline();
  });
}

function rendreTout() {
  rendreBarreControle();
  rendreTotauxTokens();
  rendreValidations();
  rendreQuestions();
  rendreArbre();
  rendrePanneauCentral();
  rendreTimeline();
  rendreMessages();
}

// --- Rendu DOM (strictement textContent, jamais innerHTML) ---

// Question du chef général : la réponse est le prochain message envoyé en bas.
function rendreQuestions() {
  // Essai fini ou arrêté : une question restée sans réponse n'attend plus personne.
  const enAttente = projetEnCours()
    ? (etat.controle.questions || []).filter((q) => q.reponse === null || q.reponse === undefined)
    : [];
  const champ = document.getElementById('champ-message');
  if (enAttente.length === 0) {
    dom.bandeauQuestions.classList.add('cache');
    dom.listeQuestions.replaceChildren();
    majChampMessage();
    return;
  }
  const dejaVisible = !dom.bandeauQuestions.classList.contains('cache');
  dom.bandeauQuestions.classList.remove('cache');
  const frag = document.createDocumentFragment();
  for (const q of enAttente) {
    const ligne = creerEl('div', 'item-validation');
    const bloc = creerEl('div', 'item-validation-texte');
    bloc.appendChild(creerEl('div', 'item-validation-sujet', q.question || q.id));
    bloc.appendChild(creerEl('div', 'item-validation-demande', 'Réponds dans le champ en bas de la page.'));
    ligne.appendChild(bloc);
    frag.appendChild(ligne);
  }
  dom.listeQuestions.replaceChildren(frag);
  champ.placeholder = 'Ta réponse au chef général';
  if (!dejaVisible) {
    champ.focus();
  }
}

// Essai fini : personne ne lit plus les messages ; le champ sert alors à relancer l'équipe.
function projetEnCours() {
  const p = etat.projets.find((x) => x.nom === etat.projetActif);
  return !p || p.en_cours !== false;
}

// À qui parle le champ du bas : l'agent sélectionné dans l'arbre (l’utilisateur lui parle directement),
// sauf le chef racine et Gemini (pas de conversation à reprendre) : alors c'est le chef.
function destinataireMessage() {
  const ag = etat.agentSelectionne ? etat.agents.get(etat.agentSelectionne) : null;
  if (!ag || !ag.parent || ag.modele === 'gemini') {
    return '';
  }
  return ag.nom;
}

function majChampMessage() {
  const questions =
    projetEnCours() &&
    (etat.controle.questions || []).some((q) => q.reponse === null || q.reponse === undefined);
  if (questions) {
    return;
  }
  const enCours = projetEnCours();
  const champ = document.getElementById('champ-message');
  const bouton = document.getElementById('btn-envoyer-message');
  const dest = destinataireMessage();
  if (dest) {
    champ.placeholder = enCours
      ? 'Message à ' + dest + ' (il le lit à la fin de son étape en cours)'
      : 'Demande une retouche à ' + dest + ' : il reprend son travail là où il l’a laissé';
    bouton.textContent = enCours ? 'Envoyer à ' + dest : 'Retoucher';
    return;
  }
  champ.placeholder = enCours
    ? 'Message au chef (le chef de projet dès qu’il travaille)'
    : 'Essai terminé : écris une nouvelle consigne pour relancer l’équipe sur ce projet';
  bouton.textContent = enCours ? 'Envoyer' : 'Relancer';
}

// Bêta : l'appli du projet lancée pour que l’utilisateur l'essaie (adresse donnée par /api/projets).
function majBoutonsBeta() {
  const p = etat.projets.find((x) => x.nom === etat.projetActif);
  const adresse = (p && p.beta) || '';
  const btn = document.getElementById('btn-beta');
  if (!btn.disabled) {
    btn.textContent = adresse ? 'Ouvrir la bêta' : 'Voir la bêta';
  }
  document.getElementById('btn-arreter-beta').classList.toggle('cache', !adresse);
}

async function voirBeta() {
  const nom = etat.projetActif;
  if (!nom) {
    return;
  }
  // Ouvert tout de suite (dans le clic), sinon Safari bloque la fenêtre ouverte après l'attente.
  const onglet = window.open('', '_blank');
  if (onglet) {
    onglet.document.title = 'Bêta de ' + nom;
    onglet.document.body.textContent = 'Lancement de la bêta de « ' + nom + ' »…';
  }
  const btn = document.getElementById('btn-beta');
  btn.disabled = true;
  btn.textContent = 'Lancement…';
  try {
    const p = etat.projets.find((x) => x.nom === nom);
    let adresse = p && p.beta;
    if (!adresse) {
      const rep = await apiPost('/api/projets/' + encodeURIComponent(nom) + '/beta', {});
      adresse = rep.adresse;
    }
    if (!/^http:\/\/localhost:\d+(\/|$)/.test(adresse || '')) {
      throw new Error('adresse inattendue : ' + adresse);
    }
    if (onglet) {
      onglet.opener = null; // la bêta ne peut pas rediriger la page de l'équipe
      onglet.location.href = adresse;
    } else {
      // fenêtre bloquée par le navigateur : on donne l'adresse plutôt que de quitter cette page
      window.alert('La bêta tourne : ouvre ' + adresse + ' dans un nouvel onglet.');
    }
    await chargerProjets();
  } catch (err) {
    if (onglet) {
      onglet.close();
    }
    window.alert('Impossible de lancer la bêta : ' + err.message);
  } finally {
    btn.disabled = false;
    majBoutonsBeta();
  }
}

async function arreterBeta() {
  const nom = etat.projetActif;
  if (!nom) {
    return;
  }
  try {
    await apiPost('/api/projets/' + encodeURIComponent(nom) + '/beta/arreter', {});
    await chargerProjets();
  } catch (err) {
    window.alert('Impossible d’arrêter la bêta : ' + err.message);
  }
}

function rendreOnglets() {
  majBoutonsBeta();
  rendreQuestions(); // l'état « en cours » a pu changer : bandeau de question et champ du bas
  dom.btnVueEnsemble.classList.toggle('actif', etat.vueEnsemble);
  const frag = document.createDocumentFragment();
  for (const p of etat.projets) {
    const actif = !etat.vueEnsemble && p.nom === etat.projetActif;
    const btn = creerEl('button', 'onglet' + (actif ? ' actif' : ''));
    btn.type = 'button';
    btn.append(creerPastille(p.etat || ''), creerEl('span', '', p.nom));
    btn.addEventListener('click', () => ouvrirProjet(p.nom, true));
    frag.appendChild(btn);
  }
  dom.listeOnglets.replaceChildren(frag);
}

function rendreVueEnsemble(forcer = false) {
  const snapshot = JSON.stringify(etat.projets);
  if (!forcer && snapshot === etat.snapshotVueEnsemble) {
    return;
  }
  etat.snapshotVueEnsemble = snapshot;

  const nb = etat.projets.length;
  dom.vueEnsembleCompte.textContent =
    nb === 0 ? '' : nb + (nb > 1 ? ' projets' : ' projet');

  if (nb === 0) {
    dom.grilleProjets.replaceChildren(
      creerEl('p', 'vue-ensemble-vide', 'Aucun projet. Crée-en un avec +')
    );
    return;
  }

  const frag = document.createDocumentFragment();
  for (const p of etat.projets) {
    const carte = creerEl('button', 'carte-projet');
    carte.type = 'button';

    // En-tête : nom + pastille d'état lisible
    const entete = creerEl('div', 'carte-projet-entete');
    entete.appendChild(creerEl('span', 'carte-projet-nom', p.nom));
    const { statutCss, libelle } = statutProjetLisible(p);
    const badge = creerEl('span', 'carte-projet-statut');
    badge.append(creerPastille(statutCss), creerEl('span', '', libelle));
    entete.appendChild(badge);
    carte.appendChild(entete);

    // Objectif
    if (p.objectif) {
      carte.appendChild(creerEl('div', 'carte-projet-objectif', p.objectif));
    }

    // Début du rapport
    const aRapport = Boolean(p.rapport);
    carte.appendChild(
      creerEl(
        'div',
        'carte-projet-rapport' + (aRapport ? '' : ' vide'),
        aRapport ? p.rapport : 'Pas encore de rapport'
      )
    );

    // Pied : tokens entrée / sortie + date relative du dernier événement
    const pied = creerEl('div', 'carte-projet-pied');
    const entree = (p.tokens && p.tokens.entree) || 0;
    const sortie = (p.tokens && p.tokens.sortie) || 0;
    pied.appendChild(
      creerEl(
        'span',
        'carte-projet-tokens',
        formaterTokens(entree) + ' in / ' + formaterTokens(sortie) + ' out'
      )
    );
    const dateEl = creerEl('span', 'carte-projet-date', formaterDateRelative(p.dernier));
    if (p.dernier) {
      const d = new Date(p.dernier);
      if (!Number.isNaN(d.getTime())) {
        dateEl.title = d.toLocaleString('fr-FR');
      }
    }
    pied.appendChild(dateEl);
    carte.appendChild(pied);

    carte.addEventListener('click', () => ouvrirProjet(p.nom, true));
    frag.appendChild(carte);
  }
  dom.grilleProjets.replaceChildren(frag);
}

function rendreBarreControle() {
  const etatCtrl = etat.controle.etat || 'marche';
  dom.etatControle.textContent = etatCtrl;
  dom.etatControle.dataset.etat = etatCtrl;

  const estStop = etatCtrl === 'stop';
  dom.btnPauseReprendre.textContent = etatCtrl === 'pause' ? 'Reprendre' : 'Pause';
  dom.btnPauseReprendre.disabled = estStop;
  dom.btnStop.disabled = estStop;
}

function rendreTotauxTokens() {
  const frag = document.createDocumentFragment();
  if (etat.tokensParModele.size === 0) {
    frag.appendChild(creerEl('span', 'token-modele', 'Tokens : —'));
  } else {
    for (const [modele, tot] of etat.tokensParModele.entries()) {
      const texte =
        modele +
        ' : ' +
        formaterTokens(tot.entree) +
        ' in / ' +
        formaterTokens(tot.sortie) +
        ' out';
      frag.appendChild(creerEl('span', 'token-modele', texte));
    }
  }
  dom.totauxTokens.replaceChildren(frag);
}

function rendreValidations() {
  const enAttente = (etat.controle.validations || []).filter(
    (v) => (v.valide === null || v.valide === undefined) && !v.refuse
  );
  if (enAttente.length === 0) {
    dom.bandeauValidations.classList.add('cache');
    dom.listeValidations.replaceChildren();
    return;
  }

  dom.bandeauValidations.classList.remove('cache');
  const frag = document.createDocumentFragment();

  for (const v of enAttente) {
    const ligne = creerEl('div', 'item-validation');
    const blocTexte = creerEl('div', 'item-validation-texte');
    if (v.explication) {
      const premiere = String(v.sujet || v.id).split('\n')[0];
      blocTexte.appendChild(creerEl('div', 'item-validation-titre',
        premiere.length > 140 ? premiere.slice(0, 140) + '…' : premiere));
      // en mots simples : ce qui se passera si on valide (écrit par l'orchestrateur, sans IA)
      blocTexte.appendChild(creerEl('div', 'item-validation-explication', v.explication));
    }
    const details = creerEl('details', 'item-validation-details');
    details.appendChild(creerEl('summary', '', v.explication ? 'Détail technique' : 'Détail'));
    details.appendChild(creerEl('div', 'item-validation-sujet', v.sujet || v.id));
    if (v.explication) {
      blocTexte.appendChild(details);
    } else {
      blocTexte.appendChild(creerEl('div', 'item-validation-sujet', v.sujet || v.id));
    }

    const btnValider = creerEl('button', 'btn btn-primaire', 'Valider');
    btnValider.type = 'button';
    const btnRefuser = creerEl('button', 'btn', 'Refuser');
    btnRefuser.type = 'button';
    btnRefuser.title = 'Refuser cette demande sans arrêter le projet';
    btnValider.addEventListener('click', () => validerDemande(v.id, btnValider, 'valider', btnRefuser));
    btnRefuser.addEventListener('click', () => validerDemande(v.id, btnRefuser, 'refuser', btnValider));
    const boutons = creerEl('div', 'item-validation-boutons');
    boutons.append(btnValider, btnRefuser);

    ligne.append(blocTexte, boutons);
    frag.appendChild(ligne);
  }

  dom.listeValidations.replaceChildren(frag);
}

// ---------- Arbre repliable (mémorisé par projet dans le navigateur) ----------

function cleReplies() {
  return 'equipe-replies-' + (etat.projetActif || '');
}

function branchesRepliees() {
  try {
    return new Set(JSON.parse(localStorage.getItem(cleReplies()) || '[]'));
  } catch {
    return new Set();
  }
}

function enregistrerReplies(ensemble) {
  try {
    localStorage.setItem(cleReplies(), JSON.stringify(Array.from(ensemble)));
  } catch {
    /* stockage indisponible : le pliage reste valable jusqu'au prochain rendu */
  }
  rendreArbre();
}

function basculerBranche(nom) {
  const r = branchesRepliees();
  if (r.has(nom)) r.delete(nom);
  else r.add(nom);
  enregistrerReplies(r);
}

function toutReplier() {
  const parents = new Set();
  for (const ag of etat.agents.values()) {
    if (ag.parent && etat.agents.has(ag.parent)) parents.add(ag.parent);
  }
  // La racine reste ouverte : on voit ses agents directs, chacun replié
  for (const ag of etat.agents.values()) {
    if (!ag.parent || !etat.agents.has(ag.parent)) parents.delete(ag.nom);
  }
  enregistrerReplies(parents);
}

function toutDeplier() {
  enregistrerReplies(new Set());
}

function rendreArbre() {
  if (etat.agents.size === 0) {
    dom.arbreAgents.replaceChildren(creerEl('div', 'vide-colonne', 'En attente des agents…'));
    return;
  }

  // Regrouper les agents par parent
  const enfantsParParent = new Map();
  const racines = [];

  const listeTriee = Array.from(etat.agents.values()).sort((a, b) => a.ordre - b.ordre);
  for (const ag of listeTriee) {
    if (!ag.parent || !etat.agents.has(ag.parent)) {
      racines.push(ag);
    } else {
      if (!enfantsParParent.has(ag.parent)) {
        enfantsParParent.set(ag.parent, []);
      }
      enfantsParParent.get(ag.parent).push(ag);
    }
  }

  // Descendants d'un agent (pour le compteur et l'activité d'une branche repliée)
  function descendants(nom, vus = new Set()) {
    const liste = [];
    for (const enfant of enfantsParParent.get(nom) || []) {
      if (vus.has(enfant.nom)) continue;
      vus.add(enfant.nom);
      liste.push(enfant, ...descendants(enfant.nom, vus));
    }
    return liste;
  }

  const visites = new Set();
  const replies = branchesRepliees();

  function construireListe(noeuds, classeUl) {
    const ul = creerEl('ul', classeUl);
    for (const ag of noeuds) {
      if (visites.has(ag.nom)) {
        continue;
      }
      visites.add(ag.nom);

      const li = document.createElement('li');
      const enfants = enfantsParParent.get(ag.nom) || [];
      const replie = enfants.length > 0 && replies.has(ag.nom);
      const rangee = creerEl('div', 'noeud-rangee');

      // Triangle ▸ / ▾ : plie ou déplie (le clic sur le nom, lui, affiche le détail)
      if (enfants.length > 0) {
        const tri = creerEl('button', 'noeud-triangle' + (replie ? '' : ' ouvert'), '▸');
        tri.type = 'button';
        tri.setAttribute('aria-expanded', String(!replie));
        tri.setAttribute('aria-label', (replie ? 'Déplier ' : 'Replier ') + ag.nom);
        tri.title = replie ? 'Déplier' : 'Replier';
        tri.addEventListener('click', (e) => {
          e.stopPropagation();
          basculerBranche(ag.nom);
        });
        rangee.appendChild(tri);
      } else {
        rangee.appendChild(creerEl('span', 'noeud-triangle-vide'));
      }

      const estSel = ag.nom === etat.agentSelectionne;
      const btn = creerEl('button', 'noeud-agent' + (estSel ? ' selectionne' : ''));
      btn.type = 'button';

      const ligneHaut = creerEl('div', 'noeud-ligne');
      ligneHaut.append(creerPastille(ag.statut), creerEl('span', 'noeud-nom', ag.nom));
      btn.appendChild(ligneHaut);

      const meta = creerEl('div', 'noeud-meta');
      if (ag.modele) {
        meta.appendChild(creerEl('span', '', ag.modele));
      }
      if (ag.tokensEntree !== null || ag.tokensSortie !== null) {
        const txtTok =
          formaterTokens(ag.tokensEntree || 0) + '/' + formaterTokens(ag.tokensSortie || 0);
        meta.appendChild(creerEl('span', '', txtTok));
      }
      if (replie) {
        // Branche repliée : combien d'agents cachés, et ce qui s'y passe (pour ne rien rater)
        const caches = descendants(ag.nom);
        meta.appendChild(creerEl('span', 'noeud-compte', caches.length + (caches.length > 1 ? ' agents' : ' agent')));
        const enAttente = caches.filter((d) => d.statut === 'en_attente').length;
        const actifs = caches.filter((d) => d.statut === 'actif').length;
        const soucis = caches.filter((d) => d.statut === 'echec' || d.statut === 'bloque').length;
        if (enAttente) meta.appendChild(creerEl('span', 'noeud-signal attente', enAttente + ' en attente'));
        if (actifs) meta.appendChild(creerEl('span', 'noeud-signal actif', actifs + (actifs > 1 ? ' actifs' : ' actif')));
        if (soucis) meta.appendChild(creerEl('span', 'noeud-signal souci', soucis + ' en échec'));
      }
      if (meta.childNodes.length > 0) {
        btn.appendChild(meta);
      }

      btn.addEventListener('click', () => selectionnerAgent(ag.nom, true));
      rangee.appendChild(btn);
      li.appendChild(rangee);

      if (enfants.length > 0 && !replie) {
        li.appendChild(construireListe(enfants, 'arbre-enfants'));
      } else if (replie) {
        descendants(ag.nom).forEach((d) => visites.add(d.nom));
      }
      ul.appendChild(li);
    }
    return ul;
  }

  dom.arbreAgents.replaceChildren(construireListe(racines, 'arbre-liste'));
}

function rendreNoeudEvenement(ev, statutPrecedent) {
  const heure = formaterHeure(ev.horodatage);
  const type = ev.type || '';

  // Réflexion (pensée résumée)
  if (type === 'reflexion' || (!type && ev.statut === 'reflexion')) {
    const carte = creerEl('div', 'ev ev-reflexion');
    const entete = creerEl('div', 'ev-entete');
    entete.append(creerEl('span', 'ev-heure', heure), creerEl('span', '', 'Pensée'));
    carte.append(entete, creerEl('div', 'ev-corps', ev.message || ''));
    return carte;
  }

  // Appel d'outil compact
  if (type === 'outil') {
    const ligne = creerEl('div', 'ev ev-outil');
    ligne.append(
      creerEl('span', 'ev-heure', heure),
      creerEl('span', 'ev-outil-nom', ev.outil || 'outil')
    );
    const msgEl = creerEl('span', 'ev-outil-msg', tronquer(ev.message || '', 160));
    if (ev.message) {
      msgEl.title = ev.message;
    }
    ligne.appendChild(msgEl);
    return ligne;
  }

  // Texte de l'agent
  if (type === 'texte') {
    const carte = creerEl('div', 'ev ev-texte');
    const entete = creerEl('div', 'ev-entete');
    entete.appendChild(creerEl('span', 'ev-heure', heure));
    if (ev.statut && ev.statut !== statutPrecedent) {
      entete.append(creerPastille(ev.statut), creerEl('span', '', ev.statut));
    }
    carte.append(entete, creerEl('div', 'ev-corps', ev.message || ''));
    return carte;
  }

  // Changement de statut, validation, pause ou événement de fin
  const ligne = creerEl('div', 'ev ev-statut');
  ligne.append(
    creerPastille(ev.statut),
    creerEl('span', 'ev-heure', heure),
    creerEl('strong', '', ev.statut || type || 'événement')
  );

  const parties = [];
  if (type === 'validation' && ev.sujet) {
    parties.push(ev.sujet);
  }
  if (ev.message) {
    parties.push(ev.message);
  }
  if (STATUTS_FIN.has(ev.statut)) {
    parties.push(
      '(' +
        formaterTokens(ev.tokens_entree || 0) +
        ' in / ' +
        formaterTokens(ev.tokens_sortie || 0) +
        ' out)'
    );
  }
  if (parties.length > 0) {
    ligne.appendChild(creerEl('span', 'ev-statut-msg', parties.join(' — ')));
  }
  return ligne;
}

function rendrePanneauCentral() {
  const ag = etat.agentSelectionne ? etat.agents.get(etat.agentSelectionne) : null;

  if (!ag) {
    dom.agentPastille.removeAttribute('data-statut');
    dom.agentNom.textContent = 'Aucun agent';
    dom.agentRole.classList.add('cache');
    dom.agentModele.classList.add('cache');
    dom.agentStatut.classList.add('cache');
    dom.agentTokens.classList.add('cache');
    dom.btnVoirRapport.classList.add('cache');
    dom.agentTache.classList.add('cache');
    dom.filEvenements.replaceChildren(
      creerEl('div', 'vide-colonne', 'Sélectionnez un agent pour consulter son activité.')
    );
    etat.dernierAgentRendu = null;
    etat.nbEvenementsRendus = 0;
    return;
  }

  // En-tête de l'agent
  dom.agentPastille.dataset.statut = ag.statut || '';
  dom.agentNom.textContent = ag.nom;

  if (ag.role) {
    dom.agentRole.textContent = ag.role;
    dom.agentRole.classList.remove('cache');
  } else {
    dom.agentRole.classList.add('cache');
  }

  if (ag.modele) {
    dom.agentModele.textContent = ag.modele;
    dom.agentModele.classList.remove('cache');
  } else {
    dom.agentModele.classList.add('cache');
  }

  if (ag.statut) {
    dom.agentStatut.textContent = ag.statut;
    dom.agentStatut.classList.remove('cache');
  } else {
    dom.agentStatut.classList.add('cache');
  }

  if (ag.tokensEntree !== null || ag.tokensSortie !== null) {
    dom.agentTokens.textContent =
      formaterTokens(ag.tokensEntree || 0) +
      ' in / ' +
      formaterTokens(ag.tokensSortie || 0) +
      ' out';
    dom.agentTokens.classList.remove('cache');
  } else {
    dom.agentTokens.classList.add('cache');
  }

  dom.btnVoirRapport.classList.toggle('cache', !ag.rapport);

  if (ag.tache) {
    dom.agentTache.textContent = 'Tâche : ' + ag.tache;
    dom.agentTache.classList.remove('cache');
  } else {
    dom.agentTache.classList.add('cache');
  }

  // Fil chronologique : ajout incrémental si même agent, défilement auto si déjà en bas
  const fil = dom.filEvenements;
  const changementAgent = etat.dernierAgentRendu !== ag.nom;
  const etaitEnBas = fil.scrollHeight - fil.scrollTop - fil.clientHeight < 40;

  let debut = 0;
  if (changementAgent) {
    fil.replaceChildren();
    etat.dernierAgentRendu = ag.nom;
    etat.nbEvenementsRendus = 0;
  } else {
    debut = etat.nbEvenementsRendus;
  }

  if (debut < ag.evenements.length) {
    const frag = document.createDocumentFragment();
    for (let i = debut; i < ag.evenements.length; i++) {
      const statutPrec = i > 0 ? ag.evenements[i - 1].statut : '';
      frag.appendChild(rendreNoeudEvenement(ag.evenements[i], statutPrec));
    }
    fil.appendChild(frag);
    etat.nbEvenementsRendus = ag.evenements.length;
  }

  if (changementAgent || etaitEnBas) {
    fil.scrollTop = fil.scrollHeight;
  }
  majIndicateurTravail();
}

// « réfléchit… » animé sous le fil tant que l'agent sélectionné travaille
function majIndicateurTravail() {
  const ind = document.getElementById('indicateur-travail');
  const ag = etat.agentSelectionne ? etat.agents.get(etat.agentSelectionne) : null;
  const enCours = ag && (ag.statut === 'actif' || ag.statut === 'reflexion') && etat.controle.etat === 'marche';
  ind.classList.toggle('cache', !enCours);
  if (!enCours) {
    return;
  }
  const dernier = ag.evenements[ag.evenements.length - 1] || {};
  let texte = 'réfléchit…';
  if (dernier.type === 'outil') {
    texte = (dernier.outil || '').endsWith('deleguer') ? 'attend ses agents…' : 'utilise ' + (dernier.outil || 'un outil') + '…';
  }
  document.getElementById('texte-travail').textContent = ag.nom + ' ' + texte;
}

function rendreTimeline() {
  if (etat.timeline.length === 0) {
    dom.timelineDroite.replaceChildren(
      creerEl('div', 'vide-colonne', 'Aucune délégation, escalade ou validation.')
    );
    return;
  }

  const frag = document.createDocumentFragment();
  for (const item of etat.timeline) {
    const btn = creerEl('button', 'item-timeline item-timeline-' + item.genre);
    btn.type = 'button';

    const haut = creerEl('div', 'item-timeline-haut');
    haut.append(
      creerEl('span', 'item-timeline-titre', item.titre),
      creerEl('span', 'item-timeline-heure', formaterHeure(item.horodatage))
    );
    btn.appendChild(haut);

    if (item.detail) {
      btn.appendChild(creerEl('div', 'item-timeline-detail', item.detail));
    }

    btn.addEventListener('click', () => selectionnerAgent(item.agent, true));
    frag.appendChild(btn);
  }
  dom.timelineDroite.replaceChildren(frag);
}

function rendreMessages() {
  const messages = etat.controle.messages || [];
  const frag = document.createDocumentFragment();

  for (const m of messages) {
    const item = creerEl('div', 'msg-envoye');
    if (m.horodatage) {
      item.appendChild(creerEl('span', 'ev-heure', formaterHeure(m.horodatage)));
    }
    const txt = creerEl('span', 'msg-texte', m.texte || '');
    txt.title = m.texte || '';
    const etatLu = creerEl('span', 'msg-etat' + (m.lu ? ' lu' : ''), m.lu ? 'lu' : 'non lu');
    item.append(txt, etatLu);
    frag.appendChild(item);
  }

  dom.listeMessages.replaceChildren(frag);
}

// --- Actions utilisateur ---

async function envoyerControle(action) {
  if (!etat.projetActif) {
    return;
  }
  try {
    const url = '/api/projets/' + encodeURIComponent(etat.projetActif) + '/controle';
    const rep = await apiPost(url, { action });
    if (rep && typeof rep.etat === 'string') {
      appliquerControle(rep);
    }
  } catch (err) {
    window.alert('Impossible de modifier le contrôle : ' + err.message);
  }
}

async function validerDemande(id, bouton, action = 'valider', autre = null) {
  if (!etat.projetActif) {
    return;
  }
  bouton.disabled = true;
  if (autre) {
    autre.disabled = true;
  }
  try {
    const url = '/api/projets/' + encodeURIComponent(etat.projetActif) + '/' + (action === 'refuser' ? 'refuser' : 'valider');
    const rep = await apiPost(url, { id });
    if (rep && typeof rep.etat === 'string') {
      appliquerControle(rep);
    }
  } catch (err) {
    bouton.disabled = false;
    if (autre) {
      autre.disabled = false;
    }
    window.alert('Échec de la validation : ' + err.message);
  }
}

async function ouvrirRapport() {
  if (!etat.projetActif || !etat.agentSelectionne) {
    return;
  }
  const ag = etat.agents.get(etat.agentSelectionne);
  if (!ag || !ag.rapport) {
    return;
  }
  const fichier = ag.rapport.split('/').pop();
  dom.titreRapport.textContent = 'Rapport — ' + fichier;
  dom.contenuRapport.textContent = 'Chargement…';
  dom.dialogueRapport.showModal();

  try {
    const url =
      '/api/projets/' +
      encodeURIComponent(etat.projetActif) +
      '/rapports/' +
      encodeURIComponent(fichier);
    const res = await fetch(url, { cache: 'no-store' });
    if (!res.ok) {
      throw new Error('HTTP ' + res.status);
    }
    dom.contenuRapport.textContent = await res.text();
  } catch (err) {
    dom.contenuRapport.textContent = 'Erreur lors du chargement du rapport : ' + err.message;
  }
}

async function creerNouveauProjet(e) {
  e.preventDefault();
  const nom = dom.nouveauNom.value.trim();
  const objectif = dom.nouveauObjectif.value.trim();
  if (!nom || !objectif) {
    return;
  }

  dom.nouveauErreur.classList.add('cache');
  try {
    await apiPost('/api/projets', { nom, objectif });
    dom.dialogueNouveau.close();
    dom.formNouveauProjet.reset();
    await chargerProjets();
    ouvrirProjet(nom, true);
  } catch (err) {
    dom.nouveauErreur.textContent =
      err.status === 409 ? 'Ce projet est déjà en cours.' : err.message;
    dom.nouveauErreur.classList.remove('cache');
  }
}

async function envoyerMessage(e) {
  e.preventDefault();
  if (!etat.projetActif) {
    return;
  }
  const texte = dom.champMessage.value.trim();
  if (!texte) {
    return;
  }

  const pour = destinataireMessage();
  const enCours = projetEnCours();
  if (!enCours && !pour) {
    await relancerProjet(texte);
    return;
  }
  if (
    !enCours &&
    !window.confirm(
      pour + ' va reprendre son travail pour faire ta retouche (il se souvient de ce qu’il a fait).\n' +
        'Cela consomme des tokens.'
    )
  ) {
    return;
  }

  dom.champMessage.disabled = true;
  try {
    const url = '/api/projets/' + encodeURIComponent(etat.projetActif) + '/message';
    const rep = await apiPost(url, { texte, pour });
    if (rep && rep.retouche) {
      await chargerProjets();
    }
    dom.champMessage.value = '';
    if (rep && typeof rep.etat === 'string') {
      appliquerControle(rep);
    }
  } catch (err) {
    window.alert('Impossible d’envoyer le message : ' + err.message);
  } finally {
    dom.champMessage.disabled = false;
    dom.champMessage.focus();
  }
}

async function relancerProjet(texte) {
  const nom = etat.projetActif;
  // Publier ou reprendre un dossier : seul le chef général sait le faire. Sinon, le chef de
  // projet repart seul avec son dernier rapport (un agent Opus de moins).
  const suite = !/publi|github|d[ée]p[ôo]t|pages|copi|reprend/i.test(texte);
  const ok = window.confirm(
    'Relancer l’équipe sur « ' + nom + ' » avec cette consigne ?\n\n' +
      (suite
        ? 'Le chef de projet repart du code et de son dernier rapport.'
        : 'Ta demande parle de publier ou de reprendre un dossier : le chef général démarre.') +
      '\nCela consomme des tokens.'
  );
  if (!ok) {
    return;
  }
  dom.champMessage.disabled = true;
  try {
    const objectif = suite
      ? texte
      : 'Suite du projet : le dossier de code contient déjà le travail précédent. ' + texte;
    await apiPost('/api/projets', { nom, objectif, suite });
    dom.champMessage.value = '';
    fermerFlux();
    etat.projetActif = null;
    await chargerProjets();
    ouvrirProjet(nom, true);
  } catch (err) {
    window.alert(
      err.status === 409 ? 'Un essai tourne déjà sur ce projet.' : 'Relance impossible : ' + err.message
    );
  } finally {
    dom.champMessage.disabled = false;
  }
}

// --- Écouteurs d'événements et initialisation ---

dom.btnPauseReprendre.addEventListener('click', () => {
  const action = etat.controle.etat === 'pause' ? 'reprendre' : 'pause';
  envoyerControle(action);
});

dom.btnStop.addEventListener('click', () => {
  if (window.confirm('Arrêter ce projet ?')) {
    envoyerControle('stop');
  }
});

dom.btnVoirRapport.addEventListener('click', ouvrirRapport);
dom.btnFermerRapport.addEventListener('click', () => dom.dialogueRapport.close());

dom.btnToutDeplier.addEventListener('click', toutDeplier);
dom.btnToutReplier.addEventListener('click', toutReplier);

dom.btnMarque.addEventListener('click', () => ouvrirVueEnsemble(true));
dom.btnVueEnsemble.addEventListener('click', () => ouvrirVueEnsemble(true));

dom.btnNouveauProjet.addEventListener('click', () => {
  dom.nouveauErreur.classList.add('cache');
  dom.dialogueNouveau.showModal();
  dom.nouveauNom.focus();
});

dom.btnAnnulerNouveau.addEventListener('click', () => dom.dialogueNouveau.close());
dom.formNouveauProjet.addEventListener('submit', creerNouveauProjet);
dom.formMessage.addEventListener('submit', envoyerMessage);

window.addEventListener('hashchange', () => {
  if (estHashVueEnsemble()) {
    if (!etat.vueEnsemble) {
      ouvrirVueEnsemble(false);
    }
    return;
  }
  const nom = lireProjetDepuisHash();
  if (nom && (etat.vueEnsemble || nom !== etat.projetActif)) {
    ouvrirProjet(nom, false);
  }
});

window.addEventListener('beforeunload', fermerFlux);

// Enregistrement du service worker pour le fonctionnement hors ligne
if ('serviceWorker' in navigator) {
  navigator.serviceWorker.register('sw.js').catch(() => {});
}

// Démarrage : ouvrir la vue d'ensemble ou le projet de l'URL, puis rafraîchir la liste toutes les 5 s
if (estHashVueEnsemble()) {
  ouvrirVueEnsemble(false);
} else {
  const projetInitial = lireProjetDepuisHash();
  if (projetInitial) {
    ouvrirProjet(projetInitial, false);
  }
}
chargerProjets();
window.setInterval(chargerProjets, INTERVALLE_PROJETS_MS);


// --- Rafraîchir, version, aide ---

document.getElementById('btn-rafraichir').addEventListener('click', async () => {
  await chargerProjets();
  if (etat.projetActif) {
    ouvrirProjet(etat.projetActif, false); // repart d'un état vide et rouvre le flux
  }
});

const dialogueAide = document.getElementById('dialogue-aide');
document.getElementById('btn-aide').addEventListener('click', () => dialogueAide.showModal());
document.getElementById('btn-fermer-aide').addEventListener('click', () => dialogueAide.close());

fetch('/api/version', { cache: 'no-store' })
  .then((r) => (r.ok ? r.json() : null))
  .then((d) => {
    if (d && d.version) {
      document.getElementById('version').textContent = 'v' + d.version;
    }
  })
  .catch(() => {});


// --- Supprimer le projet : corbeille locale (projets/.corbeille/), GitHub jamais touché ---

document.getElementById('btn-beta').addEventListener('click', voirBeta);
document.getElementById('btn-arreter-beta').addEventListener('click', arreterBeta);

document.getElementById('btn-supprimer').addEventListener('click', async () => {
  const nom = etat.projetActif;
  if (!nom) {
    return;
  }
  const ok = window.confirm(
    'Supprimer le projet « ' + nom + ' » ?\n\n' +
    'Il disparaît de la page et son dossier part dans la corbeille locale (projets/.corbeille/), ' +
    'où on peut le récupérer. Rien n\'est supprimé sur GitHub.'
  );
  if (!ok) {
    return;
  }
  try {
    await apiPost('/api/projets/' + encodeURIComponent(nom) + '/supprimer', {});
  } catch (err) {
    window.alert('Suppression impossible : ' + err.message);
    return;
  }
  fermerFlux();
  etat.projetActif = null;
  history.replaceState(null, '', location.pathname);
  dom.vueProjet.classList.add('cache');
  dom.etatVide.classList.remove('cache');
  await chargerProjets();
});
