window.addEventListener('load', () => {
    setTimeout(_ => {
        document.querySelector('.loading').style.display = 'none';
        document.querySelector('.container').style.display = 'flex';
    }, 300);
})

let currentPopup;
let currentInput;

let connected;

let selectedIdVehicle;
let selectedIdTypeSubject;
let selectedIdSubject;
let selectedIdVector;
let selectedIdMaterial;

let selectedIdWeight;
let numberInOutSelectedIdWeight;
let dataInExecution;

let isRefreshing = false;

let pathname = '';

pathname = '/gateway';

let lastSlashIndex = window.location.pathname.lastIndexOf('/');

pathname = lastSlashIndex !== -1 ? pathname.substring(0, lastSlashIndex) : pathname;

let snackbarTimeout;

// Chiavi corte del peso in tempo reale (tabella in documentations/API.md)
let data_weight_realtime = {
    s: undefined, // status
    t: undefined, // type
    n: undefined, // net_weight
    g: undefined, // gross_weight
    a: undefined, // tare
    u: undefined, // unite_measure
    p: null, // potential_net_weight
    o: null // over_max_theshold
};

let _data;
let reconnectTimeout;

let url = new URL(window.location.href);
let currentWeigherPath = null;

let return_pdf_copy_after_weighing = false;

let instances = {};

let firmwareValue;
let modelNameValue;
let serialNumberValue;
let minWeightValue;
let maxWeightValue;
let divisionValue;
let maxThesholdValue;

let confirmWeighing;

let access_id;

const buttons = document.querySelectorAll("button");
const selectedIdWeigher = document.querySelector('.list-weigher');
const tareButton = document.getElementById('tareButton');
const zeroButton = document.getElementById('zeroButton');
const presetTareButton = document.getElementById('pTareButton');
const inButton = document.getElementById('inButton')
const printButton = document.getElementById('printButton');
const outButton = document.getElementById('outButton');
const firmware = document.getElementById('firmware');
const modelName = document.getElementById('modelName');
const serialNumber = document.getElementById('serialNumber');
const minWeight = document.getElementById('minWeight');
const maxWeight = document.getElementById('maxWeight');
const division = document.getElementById('division');
const cams = document.querySelector('#cams');
const reconnectionButton = document.getElementById('reconnectionButton');

let requestIdCounter = 0;
const pendingRequests = new Map();

document.addEventListener('DOMContentLoaded', async () => {
    fetch('/api/config-weigher/configuration')
    .then(res => res.json())
    .then(res => {
        currentWeigherPath = localStorage.getItem('currentWeigherPath');
        return_pdf_copy_after_weighing = res["return_pdf_copy_after_weighing"];
        let selected = false;
        for (let instance in res["weighers"]) {
            for (let weigher in res["weighers"][instance]["nodes"]) {
                const option = document.createElement('option');
                option.value = `?instance_name=${instance}&weigher_name=${weigher}`;
                option.innerText = `${weigher}`;
                if (option.value === currentWeigherPath) {
                    option.selected = true
                    selected = true;
                };
                selectedIdWeigher.appendChild(option);
            }
        }
        if (selected === false) selectedIdWeigher.selectedIndex = 0;
        // Innesca l'evento 'change' manualmente
        selectedIdWeigher.dispatchEvent(new Event('change'));
        instances = res["weighers"];
        if (selectedIdWeigher.children.length > 1) {
            selectedIdWeigher.style.visibility = 'visible';
        } 
    });
});

selectedIdWeigher.addEventListener('change', (event) => {
    currentWeigherPath = event.target.value;
    if (currentWeigherPath) {
        closeWebSocket();
        document.getElementById('netWeight').innerText = "N/A";
        connectWebSocket(`api/command-weigher/realtime${currentWeigherPath}`, updateUIRealtime)
        getInstanceWeigher(currentWeigherPath)
        .then(() => localStorage.setItem('currentWeigherPath', currentWeigherPath))
    }
});

// Aggiungi gli event listener per gli eventi online e offline
window.addEventListener('online', updateOnlineStatus);
window.addEventListener('offline', updateOnlineStatus);

window.onbeforeunload = function() {
    isRefreshing = true; // Imposta il flag prima del refresh
    clearTimeout(reconnectTimeout);
};

// Chiudi il popup quando si fa clic all'esterno
window.onclick = function(event) {
    const popup = document.getElementById(currentPopup);
    if (event.target === popup && currentPopup !== "reconnectionPopup") {
        closePopup(currentPopup);
    }
};

async function getInstanceWeigher(path) {
    await fetch(`/api/config-weigher/instance/node${path}`)
    .then(res => {
        if (res.status === 404) {
            alert("La pesa selezionata non è presente nella configurazione perché potrebbe essere stata cancellata, è necessario aggiornare la pagina.");
        }
        return res.json();        
    })
    .catch(error => console.error('Errore nella fetch:', error));
}

async function sendWebSocketRequest(action, data, callback_anagrafic, custom_execute_callback = false) {
    return new Promise((resolve, reject) => {
        if (!_data || _data.readyState !== WebSocket.OPEN) {
            reject(new Error("WebSocket is not connected"));
            return;
        }

        // Create a unique request ID
        const idRequest = ++requestIdCounter;

        // Store the promise callbacks
        pendingRequests.set(idRequest, { resolve, reject, callback_anagrafic, custom_execute_callback });

        // Send the request with the ID
        const message = { action, ...data, idRequest };
        _data.send(JSON.stringify(message));

        // Set a timeout to clean up if no response comes
        setTimeout(() => {
            if (pendingRequests.has(idRequest)) {
                pendingRequests.delete(idRequest);
                // reject(new Error("Request timed out"));
            }
        }, 10000); // 10 second timeout
    });
}

// Example of using WebSocket for selectAnagrafic
async function selectAnagrafic(idRecord, type, anagrafic = itemName, callback_anagrafic = null, custom_execute_callback = false) {
    try {
        const response = await sendWebSocketRequest("lock", { idRecord, type, anagrafic }, callback_anagrafic, custom_execute_callback);
        return response.data;
    } catch (error) {
        console.error("Error selecting anagrafic:", error);
        throw error;
    }
}

// Example of using WebSocket for deselectAnagrafic
async function deselectAnagrafic(idRecord, anagrafic = itemName, callback_anagrafic = null, custom_execute_callback = false) {
    try {
        const type = "";
        const response = await sendWebSocketRequest("unlock", { idRecord, type, anagrafic }, callback_anagrafic, custom_execute_callback);
        return response;
    } catch (error) {
        console.error("Error deselecting anagrafic:", error);
        throw error;
    }
}

function scrollToSelectedItem() {
    const selectedItem = document.querySelector('.selected');
    if (selectedItem) {
        selectedItem.scrollIntoView({
            behavior: 'smooth',
            block: 'nearest',
            inline: 'start'
        });
    }
}

function isDate(string) {
    const date = new Date(string);
    return !isNaN(date.getTime());
}

async function showSuggestions(name_list, inputHtml, filter, inputValue, columns_to_obscure, popup, showList, condition = null, valueCondition = null) {
    const suggestionsList = document.getElementById(showList);
    suggestionsList.innerHTML = ""; // Pulisce la lista precedente

    let currentId;
    let anagrafic_to_set;

    // Opzionale: salva l'ID dell'elemento selezionato
    if (showList === 'suggestionsListPlateVehicle') {
        currentId = selectedIdVehicle;
        anagrafic_to_set = 'vehicle';
    } else if (showList === 'suggestionsListSocialReasonSubject') {
        currentId = selectedIdSubject;
        anagrafic_to_set = 'subject';
    } else if (showList === 'suggestionsListSocialReasonVector') {
        currentId = selectedIdVector;
        anagrafic_to_set = 'vector';
    } else if (showList === 'suggestionsListMaterial') {
        currentId = selectedIdMaterial;
        anagrafic_to_set = 'material';
    }

    const alphabeticalField = name_list === 'vehicle' ? 'plate'
                             : name_list === 'material' || name_list === 'operator' ? 'description'
                             : 'social_reason';
    let url = `/api/anagrafic/${name_list}/list?order_by=${alphabeticalField}&order_direction=asc&`;

    if (anagrafic_to_set === 'vehicle' && selectedIdWeight === null) url += `permanentAssociatedFirstToWeighing1=true&`;

    if (inputValue) url += `${filter}=${inputValue}%`;

    // Eseguire una chiamata HTTP per ottenere la lista
    const response = await fetch(url)
    .then(response => response.json())
    .catch(error => console.error(error)); // Sostituisci con l'URL del tuo endpoint

    response.data.forEach(suggestion => {
        if (suggestion[filter] && suggestion.selected !== true || suggestion.id === currentId) {
            const li = document.createElement("li");

            li.onclick = () => {
                fetch(`/api/data${currentWeigherPath}`, {
                    method: 'PATCH',
                    headers: {
                        'Content-Type': 'application/json'
                    },
                    body: JSON.stringify({
                        data_in_execution: {
                            [anagrafic_to_set]: {
                                id: parseInt(suggestion.id)
                            }
                        }
                    })
                })
                .then(res => res.json())
                .then(res => {
                    if (res.detail) showSnackbar("snackbar", res.detail, 'rgb(255, 208, 208)', 'black');
                    else closePopup();
                });
            };

            let text = highlightText(suggestion, inputValue, filter);
            for (const [key, value] of Object.entries(suggestion)) {
                if (value && typeof(value) !== 'object' && !columns_to_obscure.includes(key) && key !== filter && key !== 'selected' && key !== 'id') text += `  -   ${value}`;
            }

            if (text) {
                if (
                    anagrafic_to_set === 'vehicle' && 
                    selectedIdWeight === null && 
                    "accesses" in suggestion && 
                    suggestion.accesses.length > 0 && 
                    suggestion.accesses[suggestion.accesses.length - 1].number_in_out === null &&
                    suggestion.accesses[suggestion.accesses.length - 1].status !== 'Chiusa'
                ) {
                    if (suggestion.accesses[suggestion.accesses.length - 1].in_out.length === 0 ||
                        suggestion.accesses[suggestion.accesses.length - 1].in_out.length > 0 && 
                        suggestion.accesses[suggestion.accesses.length - 1].in_out[suggestion.accesses[suggestion.accesses.length - 1].in_out.length - 1].idWeight2 !== null
                    ) {
                        li.classList.add('permanent-associated');
                        text = `<span>${text}</span><span>⭐</span>`;
                    }
                }
                li.innerHTML = text; // Evidenzia il testo
                li.dataset.id = suggestion.id
    
                if (suggestion.id == currentId) {
                    li.classList.add('selected');
                }
    
                suggestionsList.appendChild(li);
            }
        }
    });

    const selected = suggestionsList.querySelector('.selected');
    if (selected) {
        selected.scrollIntoView({
            behavior: 'instant',
            block: 'nearest',
            inline: 'start'
        });
    }
}

// function highlightText(suggestion, input, filter) {
//     const regex = new RegExp(`(${input})`, 'gi'); // Regex per evidenziare
//     return suggestion[filter] ? suggestion[filter].replace(regex, `<span class="highlight">$1</span>`) : '';
// }

function highlightText(suggestion, input, filter) {
    // Creiamo un'espressione regolare che cerca l'input solo all'inizio della stringa
    const regex = new RegExp(`^(${input})`, 'i');
    if (suggestion[filter]) {
        // Se c'è una corrispondenza all'inizio, evidenziala
        if (regex.test(suggestion[filter])) {
            return suggestion[filter].replace(regex, '<span class="highlight">$1</span>');
        }
        // Altrimenti, restituisci la stringa originale senza evidenziazioni
        return suggestion[filter];
    }
    return '';
}

function changeContent(type, value) {
    document.getElementById('header').innerHTML = `${type} <span class="arrow">▼</span>`;
    isCustomerSupplier = value;
}

function updateOnlineStatus() {
    if (location.protocol === "https:") {
        console.error("WebSocket error. Trying to reconnect...");
        document.querySelector('.loading').style.display = 'flex';
        document.querySelector('.container').style.display = 'none';
        attemptReconnect();
    }
}

// script.js
function showSnackbarDashboard(message) {
    const snackbar = document.getElementById("snackbar-dashboard");
    snackbar.textContent = message; // Imposta il messaggio
    snackbar.className = "show"; // Aggiungi la classe "show"

    // Cancella il timeout precedente se esiste
    if (snackbarTimeout) {
        clearTimeout(snackbarTimeout);
    }

    // Dopo 5 secondi, nascondi lo snackbar
    snackbarTimeout = setTimeout(() => {
        if (snackbar.className === "show") {
            snackbar.className = snackbar.className.replace("show", ""); // Rimuovi la classe
        }
    }, 5000); // Durata in millisecondi
}

function openPopup(name, input) {
    currentPopup = name;
    currentInput = input;
    const popup = document.getElementById(name);
    const popupContent = popup.querySelector(".popup-content");
    popup.style.display = "flex"; // Mostra il popup
    setTimeout(() => {
        popupContent.classList.add("show"); // Aggiungi la classe per mostrare
        if (input) popupContent.querySelector("input").focus(); // Imposta il focus sull'input
    }, 10); // Breve ritardo per assicurarsi che il display sia impostato
}

function closePopup() {
    if (currentPopup) {
        const popup = document.getElementById(currentPopup);
        const popupContent = popup.querySelector(".popup-content");
        const buttons = popup.querySelectorAll("button");
        
        const input = document.getElementById(currentInput);
        if (input) input.value = "";

        // Rimuovi la classe per nascondere
        popupContent.classList.remove("show");
        
        // Aspetta il tempo di transizione prima di nascondere il popup
        setTimeout(() => {
            popup.style.display = "none"; // Nascondi il popup
            buttons.forEach(button => button.disabled = false);
        }, 300); // Tempo della transizione
    }
}

function connectWebSocket(path, exe) {
    // Ottieni la base URL del dominio corrente
    let baseUrl = window.location.origin + pathname;

    baseUrl = baseUrl.replace(/^http/, (match) => match === 'http' ? 'ws' : 'wss');

    // Costruisci l'URL WebSocket
    const websocketUrl = `${baseUrl}/${path}`;

    closeWebSocket(); // Chiude la connessione WebSocket precedente se esiste

    _data = new WebSocket(websocketUrl);

    _data.addEventListener('message', (e) => {
        exe(e);
    });

    _data.addEventListener('open', () => {
        enableAllElements();
        reconnectionButton.disabled = true;
        closePopup('reconnectionPopup');
    })

    _data.addEventListener('error', () => {
        if (!isRefreshing) {
            closeWebSocket();
            disableAllElements();
            reconnectionButton.disabled = false;
            document.querySelector('#reconnectionPopup .popup-content p').textContent = "Clicca ok per riconnettere...";
            openPopup('reconnectionPopup');
        }
    });

    _data.addEventListener('close', () => {
        if (!isRefreshing) {
            disableAllElements();
            reconnectionButton.disabled = false;
            document.querySelector('#reconnectionPopup .popup-content p').textContent = "Clicca ok per riconnettere...";
            openPopup('reconnectionPopup');
        }
    });
}

function attemptReconnect() {
    reconnectionButton.disabled = true;
    closeWebSocket();
    document.querySelector('#reconnectionPopup .popup-content p').textContent = "Riconnessione in corso...";
    connectWebSocket(`api/command-weigher/realtime${currentWeigherPath}`, updateUIRealtime);
    getInstanceWeigher(currentWeigherPath);
}

function closeWebSocket() {
    if (_data) {
        _data.close(); // Chiude la connessione WebSocket
        _data = null;  // Imposta _data a null per indicare che la connessione è chiusa
    }
}

function isNumeric(value) {
    return !isNaN(value) && value !== "";
}

function updateUIRealtime(e) {
    const obj = JSON.parse(e.data);
    if (obj.command_in_executing) {
        if (obj.command_in_executing == "TARE") showSnackbar("snackbar", "Tara", 'rgb(208, 255, 208)', 'black');
        if (obj.command_in_executing == "PRESETTARE") showSnackbar("snackbar", "Preset tara", 'rgb(208, 255, 208)', 'black');
        if (obj.command_in_executing == "ZERO") showSnackbar("snackbar", "Zero", 'rgb(208, 255, 208)', 'black');
        if (obj.command_in_executing == "WEIGHING") {
            showSnackbar("snackbar", "Pesando...", 'rgb(208, 255, 208)', 'black');
            buttons.forEach(button => {
                button.disabled = true;
                button.classList.add("disabled-button"); // Aggi
            });
        }                    
    } else if (obj.weight_executed) {
        if (obj.weight_executed.gross_weight != "") {
            let message = `Pesata eseguita! Bilancia: ${obj.weigher_name}.`;
            if (obj.weight_executed.pid != "") {
                message += ` Pid: ${obj.weight_executed.pid}`;
                obj.data_assigned = JSON.parse(obj.data_assigned);
                if (obj.data_assigned.id === access_id) {
                    const id_in_out = obj.data_assigned.in_out[obj.data_assigned.in_out.length-1]["id"]
                    const typeOfWeight = obj.data_assigned.in_out[obj.data_assigned.in_out.length-1]["idWeight2"] === null ? "in" : "out";
                    const inOutPdf = instances[obj.instance_name]["nodes"][obj.weigher_name]["events"]["weighing"]["report"][typeOfWeight];
                    if (inOutPdf) {
                        fetch(`/api/anagrafic/access/in-out/pdf/${id_in_out}`)
                        .then(res => {
                            // Prendi il nome file dall'header Content-Disposition
                            const disposition = res.headers.get('Content-Disposition');
                            let filename = 'export.pdf';
                            if (disposition && disposition.indexOf('filename=') !== -1) {
                                filename = disposition
                                    .split('filename=')[1]
                                    .replace(/["']/g, '')
                                    .trim();
                            }
                            return res.blob().then(blob => ({ blob, filename }));
                        })
                        .then(({ blob, filename }) => {
                            const downloadLink = document.createElement('a');
                            downloadLink.href = window.URL.createObjectURL(blob);
                            downloadLink.download = filename;
                            document.body.appendChild(downloadLink);
                            downloadLink.click();
                            document.body.removeChild(downloadLink);
                        });
                    }
                }
            }
            showSnackbar("snackbar", message, 'rgb(208, 255, 208)', 'black');
        } else { 
            showSnackbar("snackbar", "Pesata fallita", 'rgb(255, 208, 208)', 'black');
        }
        access_id = null;
        buttons.forEach(button => {
            button.disabled = false;
            button.classList.remove("disabled-button"); // Aggi
        });
    } else if (obj.a) {
        data_weight_realtime = obj;
        net = [undefined, '0'].includes(data_weight_realtime.a);
        document.getElementById('netWeight').innerText = data_weight_realtime.n !== undefined ? data_weight_realtime.n : "N/A";
    }
}

async function diagnostic() {
    try {
        const response = await fetch(`${pathname}/diagnostic.html`);
        
        if (response.status === 404) {
            alert("La pagina di diagnostica non è disponibile.");
            return;
        }
        
        const diagnosticPopup = document.getElementById('diagnosticPopup');
        const popupContent = diagnosticPopup.querySelector('.popup-content');
        const content = diagnosticPopup.querySelector('.content');
        
        // Crea iframe
        const iframe = document.createElement('iframe');
        iframe.src = `${pathname}/diagnostic.html`;
        iframe.style.width = '100%';
        iframe.style.border = 'none';
        iframe.style.visibility = 'hidden';
        iframe.id = 'diagnosticIframe';

        iframe.onload = function() {
            setTimeout(() => {
                try {
                    const innerDoc = iframe.contentDocument || iframe.contentWindow.document;
                    iframe.style.height = innerDoc.documentElement.scrollHeight + 'px';
                } catch (e) {
                    iframe.style.height = '100%';
                } finally {
                    iframe.style.visibility = 'visible';
                }
            }, 100); // Attendi 100ms dopo il caricamento
        };

        popupContent.style.position = 'relative';
        content.innerHTML = '';
        content.appendChild(iframe);
        
        diagnosticPopup.style.display = "flex";
        popupContent.classList.add("show");
        
    } catch (error) {
        console.error('Errore nel caricamento della diagnostica:', error);
        alert("Errore nel caricamento della pagina di diagnostica.");
    }
}

function closeDiagnostic() {
    const diagnosticPopup = document.getElementById('diagnosticPopup');
    const popupContent = diagnosticPopup.querySelector('.popup-content');
    const content = diagnosticPopup.querySelector('.content');
    const iframe = document.getElementById('diagnosticIframe');
    
    if (iframe) {
        // Ferma tutti i processi JavaScript nell'iframe
        iframe.src = 'about:blank'; // Carica una pagina vuota per fermare tutto
        
        // Oppure rimuovi completamente l'iframe
        // iframe.remove();
    }
    
    // Rimuovi la classe per nascondere con animazione
    popupContent.classList.remove("show");
    
    // Nascondi il popup dopo l'animazione
    setTimeout(() => {
        diagnosticPopup.style.display = "none";
        content.innerHTML = ''; // Pulisci tutto il contenuto
    }, 300); // Tempo della transizione
}

async function printLastInOut() {
    const r = await fetch(`${pathname}/api/anagrafic/access/in-out/print-last${currentWeigherPath}`)
    .then(res => res.json())
    .catch(error => console.error('Errore nella fetch:', error));
    if (r.detail || (r.command_details && r.command_details.command_executed === false)) showSnackbar("snackbar", r.detail || r.command_details.error_message, 'rgb(255, 208, 208)', 'black');
    else showSnackbar("snackbar", r.message, 'rgb(208, 255, 208)', 'black');
}

async function handleTara() {
    const r = await fetch(`${pathname}/api/command-weigher/tare${currentWeigherPath}`)
    .then(res => res.json())
    .catch(error => console.error('Errore nella fetch:', error));
    if (r.detail || (r.command_details && r.command_details.command_executed === false)) showSnackbar("snackbar", r.detail || r.command_details.error_message, 'rgb(255, 208, 208)', 'black');
}

async function handleZero() {
    await fetch(`${pathname}/api/command-weigher/zero${currentWeigherPath}`)
    .then(res => res.json())
    .catch(error => console.error('Errore nella fetch:', error));
}

async function handlePTara() {
    let preset_tare = 0;
    const r = await fetch(`${pathname}/api/command-weigher/tare/preset${currentWeigherPath}&tare=${preset_tare}`)
    .then(res => {
        closePopup();
        return res.json();
    })
    .catch(error => console.error('Errore nella fetch:', error));
    if (r.detail || (r.command_details && r.command_details.command_executed === false)) showSnackbar("snackbar", r.detail || r.command_details.error_message, 'rgb(255, 208, 208)', 'black');
}

async function handleStampa() {
    buttons.forEach(button => {
        button.disabled = true;
        button.classList.add("disabled-button"); // Aggi
    });
    const r = await fetch(`${pathname}/api/command-weigher/print${currentWeigherPath}`)
    .then(res => {
        return res.json();
    })
    .catch(error => console.error('Errore nella fetch:', error));
    if (r && r.command_details && r.command_details.command_executed == true) {
        showSnackbar("snackbar", "Pesando...", 'rgb(208, 255, 208)', 'black');
        if (return_pdf_copy_after_weighing) access_id = r.access_id;
    } else {
        showSnackbar("snackbar", r?.command_details?.error_message || "Errore durante la pesatura", 'rgb(255, 208, 208)', 'black');
        buttons.forEach(button => {
            button.disabled = false;
            button.classList.remove("disabled-button"); // Aggi
        });
    }
}

async function inWeighing() {
    closePopup();
    buttons.forEach(button => {
        button.disabled = true;
        button.classList.add("disabled-button"); // Aggi
    });
    const r = await fetch(`${pathname}/api/command-weigher/in${currentWeigherPath}`,
        {
            method: 'POST',
            headers: {
                'Content-Type': 'application/json'
            },
            body: JSON.stringify({
                data_in_execution: dataInExecution
            })
        }
    )
    .then(res => {
        return res.json();
    })
    .catch(error => console.error('Errore nella fetch:', error));
    if (r && r.command_details && r.command_details.command_executed == true) {
        showSnackbar("snackbar", "Pesando...", 'rgb(208, 255, 208)', 'black');
        if (return_pdf_copy_after_weighing) access_id = r.access_id;
    } else {
        showSnackbar("snackbar", r?.command_details?.error_message || "Errore durante la pesatura", 'rgb(255, 208, 208)', 'black');
        buttons.forEach(button => {
            button.disabled = false;
            button.classList.remove("disabled-button"); // Aggi
        });
    }
}

async function handlePesata() {
    const vehicleMaxThreshold = dataInExecution && dataInExecution.vehicle && dataInExecution.vehicle.max_threshold;
    const grossWeight = Number(data_weight_realtime.g);
    const overVehicleThreshold = vehicleMaxThreshold && grossWeight > vehicleMaxThreshold;
    if (data_weight_realtime.o || overVehicleThreshold) {
        confirmWeighing = inWeighing;
        if (overVehicleThreshold) {
            const plate = dataInExecution.vehicle.plate || '';
            document.getElementById("over_max_theshold_description").innerHTML = `Soglia massima del veicolo <strong>${plate}</strong> di <strong>${vehicleMaxThreshold} kg</strong> superata, procedere con la pesatura?`;
        } else {
            document.getElementById("over_max_theshold_description").innerHTML = `Soglia massima di <strong>${maxThesholdValue} kg</strong> superata, procedere con la pesatura?`;
        }
        openPopup('confirmPopup');
    } else await inWeighing();
}

async function outWeighing () {
    closePopup();
    buttons.forEach(button => {
        button.disabled = true;
        button.classList.add("disabled-button"); // Aggi
    });
    const r = await fetch(`${pathname}/api/command-weigher/out${currentWeigherPath}`, {
        method: 'POST',
        headers: {
            'Content-Type': 'application/json'
        },
        body: JSON.stringify({
            id_selected: selectedIdWeight
        })
    })
    .then(res => {
        return res.json();
    })
    .catch(error => console.error('Errore nella fetch:', error));
    if (r && r.command_details && r.command_details.command_executed == true) {
        showSnackbar("snackbar", "Pesando...", 'rgb(208, 255, 208)', 'black');
        if (return_pdf_copy_after_weighing) access_id = r.access_id;
    } else {
        showSnackbar("snackbar", r?.command_details?.error_message || "Errore durante la pesatura", 'rgb(255, 208, 208)', 'black');
        buttons.forEach(button => {
            button.disabled = false;
            button.classList.remove("disabled-button"); // Aggi
        });
    }
}

async function handlePesata2() {
    const vehicleMaxThreshold = dataInExecution && dataInExecution.vehicle && dataInExecution.vehicle.max_threshold;
    const grossWeight = Number(data_weight_realtime.g);
    const overVehicleThreshold = vehicleMaxThreshold && grossWeight > vehicleMaxThreshold;
    if (data_weight_realtime.o || overVehicleThreshold) {
        confirmWeighing = outWeighing;
        if (overVehicleThreshold) {
            const plate = dataInExecution.vehicle.plate || '';
            document.getElementById("over_max_theshold_description").innerHTML = `Soglia massima del veicolo <strong>${plate}</strong> di <strong>${vehicleMaxThreshold} kg</strong> superata, procedere con la pesatura?`;
        } else {
            document.getElementById("over_max_theshold_description").innerHTML = `Soglia massima di <strong>${maxThesholdValue} kg</strong> superata, procedere con la pesatura?`;
        }
        openPopup('confirmPopup');
    } else await outWeighing();
}

function disableAllElements() {
    // Seleziona tutti i pulsanti e gli input
    const buttonsAndInputs = document.querySelectorAll('button, input, select, textarea, [role="button"]');

    // Disabilita ogni elemento trovato
    buttonsAndInputs.forEach(element => {
        element.disabled = true;
    });
}

function enableAllElements() {
    // Seleziona tutti i pulsanti e gli input
    const buttonsAndInputs = document.querySelectorAll('button, input, select, textarea, [role="button"]');

    // Abilita ogni elemento trovato
    buttonsAndInputs.forEach(element => {
        element.disabled = false;
    });
}