from fastapi import Depends, Request
from applications.middleware.auth import get_user
from applications.router.weigher.dto import DataDTO, IdentifyDTO
from applications.router.weigher.types import DataAssignedDTO
from applications.utils.utils_auth import create_access_token
from applications.utils.utils_weigher import InstanceNameWeigherDTO, get_query_params_name_node
from modules.md_database.functions.get_access_by_identify_if_uncomplete import get_access_by_identify_if_uncomplete
from modules.md_database.functions.get_access_by_identify_if_not_closed import get_access_by_identify_if_not_closed
from modules.md_database.functions.get_data_by_attribute import get_data_by_attribute
import modules.md_weigher.md_weigher as md_weigher
import asyncio
from modules.md_weigher.types import Realtime, Diagnostic, Weight, WeightTerminal
import libs.lb_config as lb_config
import libs.lb_log as lb_log
import libs.lb_watchdog as lb_watchdog
from modules.md_database.md_database import AccessStatus, TypeAccess, AccessMode, TypeSubjectEnum
from modules.md_database.functions.get_access_by_id import get_access_by_id
from modules.md_database.functions.add_data import add_data
from modules.md_database.functions.update_data import update_data
from modules.md_database.functions.delete_data import delete_data
from modules.md_database.functions.add_anagrafic_if_not_exists import add_anagrafic_if_not_exists
from modules.md_database.functions.get_data_by_id import get_data_by_id
from modules.md_database.functions.get_data_by_attributes import get_data_by_attributes
from modules.md_database.interfaces.access import Access
from modules.md_database.interfaces.user import User
import datetime as dt
from libs.lb_capture_camera import capture_camera_image
from applications.router.weigher.functions import Functions
from libs.lb_folders import structure_folder_rule, save_bytes_to_file
from applications.router.anagrafic.web_sockets import WebSocket
from applications.router.anagrafic.panel_siren.adapters import AdapterFactory
from applications.router.weigher.manager_weighers_data import weighers_data
from applications.utils.utils_report import get_data_variables, generate_html_report, generate_csv_report, save_file_dir
from libs.lb_printer import printer
import modules.md_message_broker.md_message_broker as md_message_broker
import applications.utils.utils as utils
from applications.utils.web_socket import short_keys
import threading
import time
from libs.lb_utils import base_path
from datetime import datetime
import json
from applications.utils.utils_type_subject import remember_weigher_type_subject

class CallbackWeigher(Functions, WebSocket):
	def __init__(self):
		super().__init__()

		self.automatic_weighing_process = []
		# Watchdog diagnostico: se il thread della pesa smette di mandare il peso in tempo reale
		# salva lo stack di tutti i thread (vedi libs/lb_watchdog.py)
		lb_watchdog.start(should_alert=self._watchdog_has_realtime_clients)

	def _watchdog_has_realtime_clients(self, key):
		instance_name, weigher_name = key
		if instance_name not in weighers_data or weigher_name not in weighers_data[instance_name]:
			return False
		return len(weighers_data[instance_name][weigher_name]["sockets"].manager_realtime.active_connections) > 0
  
	# ==== FUNZIONI RICHIAMABILI DENTRO LA APPLICAZIONE =================
	# Callback che verrà chiamata dal modulo dgt1 quando viene ritornata un stringa di peso in tempo reale
	def Callback_Realtime(self, instance_name: str, weigher_name: str, pesa_real_time: Realtime):
		lb_watchdog.beat((instance_name, weigher_name))
		try:
			gross_weight = pesa_real_time.gross_weight
			if gross_weight == "":
				self.switch_to_call_instance_weigher[instance_name][weigher_name] = None
				self.relay_index_tracker[instance_name][weigher_name] = 0
			numeric_gross_weight = None
			try:
				if "," in gross_weight or "." in gross_weight:
					numeric_gross_weight = float(gross_weight)
				else:
					numeric_gross_weight = int(gross_weight)
			except:
				pass
			if type(numeric_gross_weight) in [float, int]:
				switch = self.switch_to_call_instance_weigher[instance_name][weigher_name]
				if switch in ("in", "out"):
					rele_list = lb_config.g_config["app_api"]["weighers"][instance_name]["nodes"][weigher_name]["events"]["weighing"].get("set_rele", {}).get(switch, [])
					idx = self.relay_index_tracker[instance_name][weigher_name]
					if idx < len(rele_list):
						rele = rele_list[idx]
						modope = "CLOSERELE" if rele["set"] == 0 else "OPENRELE"
						rele_status = lb_config.g_config["app_api"]["weighers"][instance_name]["nodes"][weigher_name]["rele"].get(rele["rele"], 0)
						md_weigher.module_weigher.setModope(instance_name=instance_name, weigher_name=weigher_name, modope=modope, port_rele=(rele["rele"], rele_status))
						self.relay_index_tracker[instance_name][weigher_name] += 1
					else:
						self.switch_to_call_instance_weigher[instance_name][weigher_name] = 0
						self.relay_index_tracker[instance_name][weigher_name] = 0
				elif numeric_gross_weight < lb_config.g_config["app_api"]["weighers"][instance_name]["nodes"][weigher_name]["min_weight"] and self.switch_to_call_instance_weigher[instance_name][weigher_name] in [0, None]:
					data = self.getData(instance_name=instance_name, weigher_name=weigher_name)
					if data["id_selected"]["need_to_confirm"] is True:
						self.deleteData(instance_name=instance_name, weigher_name=weigher_name)
						thread = threading.Thread()
					rele_list = lb_config.g_config["app_api"]["weighers"][instance_name]["nodes"][weigher_name]["events"]["realtime"]["under_min"]["set_rele"]
					idx = self.relay_index_tracker[instance_name][weigher_name]
					if idx < len(rele_list):
						rele = rele_list[idx]
						modope = "CLOSERELE" if rele["set"] == 0 else "OPENRELE"
						rele_status = lb_config.g_config["app_api"]["weighers"][instance_name]["nodes"][weigher_name]["rele"][rele["rele"]]
						md_weigher.module_weigher.setModope(instance_name=instance_name, weigher_name=weigher_name, modope=modope, port_rele=(rele["rele"], rele_status))
						self.relay_index_tracker[instance_name][weigher_name] += 1
					if self.relay_index_tracker[instance_name][weigher_name] >= len(rele_list):
						self.relay_index_tracker[instance_name][weigher_name] = 0
						self.switch_to_call_instance_weigher[instance_name][weigher_name] = 1
				elif numeric_gross_weight >= lb_config.g_config["app_api"]["weighers"][instance_name]["nodes"][weigher_name]["min_weight"] and self.switch_to_call_instance_weigher[instance_name][weigher_name] in [1, None]:
					rele_list = lb_config.g_config["app_api"]["weighers"][instance_name]["nodes"][weigher_name]["events"]["realtime"]["over_min"]["set_rele"]
					idx = self.relay_index_tracker[instance_name][weigher_name]
					if idx < len(rele_list):
						rele = rele_list[idx]
						modope = "CLOSERELE" if rele["set"] == 0 else "OPENRELE"
						rele_status = lb_config.g_config["app_api"]["weighers"][instance_name]["nodes"][weigher_name]["rele"][rele["rele"]]
						md_weigher.module_weigher.setModope(instance_name=instance_name, weigher_name=weigher_name, modope=modope, port_rele=(rele["rele"], rele_status))
						self.relay_index_tracker[instance_name][weigher_name] += 1
					if self.relay_index_tracker[instance_name][weigher_name] >= len(rele_list):
						self.relay_index_tracker[instance_name][weigher_name] = 0
						self.switch_to_call_instance_weigher[instance_name][weigher_name] = 0
				self.autoResetTare(instance_name=instance_name, weigher_name=weigher_name, pesa_real_time=pesa_real_time, numeric_gross_weight=numeric_gross_weight)
				weight1 = weighers_data[instance_name][weigher_name]["data"]["id_selected"]["weight1"]
				if pesa_real_time.status == "ST" and weight1:
					pesa_real_time.potential_net_weight = numeric_gross_weight - weight1 if numeric_gross_weight > weight1 else weight1 - numeric_gross_weight
				else:
					pesa_real_time.potential_net_weight = None
				max_theshold = lb_config.g_config["app_api"]["weighers"][instance_name]["nodes"][weigher_name]["max_theshold"]
				if max_theshold is not None and numeric_gross_weight > max_theshold:
					pesa_real_time.over_max_theshold = True
				else:
					pesa_real_time.over_max_theshold = False
			asyncio.run(weighers_data[instance_name][weigher_name]["sockets"].manager_realtime.broadcast(short_keys(pesa_real_time.dict())))
		except Exception as e:
			lb_log.error(e)
			pass

	# Toglie in automatico la tara quando la pesa viene scaricata (lordo <= peso minimo).
	# Condizioni: c'è una tara impostata (non serve che il peso sia stabile)
	# e non c'è nessun accesso selezionato (altrimenti cancellerebbe la tara preimpostata del mezzo
	# inviata alla selezione, mentre la pesa è ancora vuota).
	def autoResetTare(self, instance_name: str, weigher_name: str, pesa_real_time: Realtime, numeric_gross_weight):
		try:
			min_weight = lb_config.g_config["app_api"]["weighers"][instance_name]["nodes"][weigher_name]["min_weight"]
			if numeric_gross_weight > min_weight:
				return
			tare_digits = "".join(c for c in str(pesa_real_time.tare or "") if c.isdigit() or c in ".,").replace(",", ".")
			try:
				tare_value = float(tare_digits) if tare_digits else 0
			except ValueError:
				return
			if tare_value == 0:
				return
			data = weighers_data[instance_name][weigher_name]["data"]
			if data["id_selected"]["id"] is not None:
				return
			# invia il comando solo se la pesa è in REALTIME e non ci sono altri comandi in coda/esecuzione
			modope = md_weigher.module_weigher.getModope(instance_name=instance_name, weigher_name=weigher_name)
			current_modope = md_weigher.module_weigher.getCurrentModope(instance_name=instance_name, weigher_name=weigher_name)
			if modope != "REALTIME" or current_modope != "REALTIME":
				return
			md_weigher.module_weigher.setModope(instance_name=instance_name, weigher_name=weigher_name, modope="PRESETTARE", presettare=0)
			lb_log.info(f"Tara {pesa_real_time.tare} rimossa in automatico su {instance_name}/{weigher_name}: pesa scaricata")
		except Exception as e:
			lb_log.warning(f"Rimozione automatica tara non riuscita: {e}")

	# Callback che verrà chiamata dal modulo dgt1 quando viene ritornata un stringa di diagnostica
	def Callback_Diagnostic(self, instance_name: str, weigher_name: str, diagnostic: Diagnostic):
		asyncio.run(weighers_data[instance_name][weigher_name]["sockets"].manager_diagnostic.broadcast(short_keys(diagnostic.dict())))

	# Callback che verrà chiamata dal modulo dgt1 quando viene ritornata un stringa di pesata
	def Callback_Weighing(self, instance_name: str, weigher_name: str, last_pesata: Weight):
		if last_pesata.data_assigned is None:
			return
		access = get_access_by_id(last_pesata.data_assigned.accessId)
		user = get_data_by_id("user", last_pesata.data_assigned.userId)
		# lb_log.warning(last_pesata.data_assigned.userId)
		if last_pesata.weight_executed.executed and not "NO" in last_pesata.weight_executed.pid:
			# SALVATAGGIO DELLA PESATA
			date = dt.datetime.now()
			str_tare = last_pesata.weight_executed.tare.value
			str_net_weight = last_pesata.weight_executed.net_weight
			str_gross_weight = last_pesata.weight_executed.gross_weight
			tare = float(str_tare) if "," in str_tare or "." in str_tare else int(str_tare)
			net_weight = float(str_net_weight) if "," in str_net_weight or "." in str_net_weight else int(str_net_weight)
			gross_weight = float(str_gross_weight) if "," in str_gross_weight or "." in str_gross_weight else int(str_gross_weight)
			is_preset_tare = last_pesata.weight_executed.tare.is_preset_tare
			is_preset_weight = lb_config.g_config["app_api"]["use_preset_weight"] and net_weight < 0
			if is_preset_weight:
				gross_weight = abs(gross_weight)
				net_weight = abs(net_weight)
			weighing = {
				"date": date,
				"weigher": weigher_name,
				"weigher_serial_number": last_pesata.weight_executed.serial_number,
				"pid": last_pesata.weight_executed.pid,
				"tare": tare,
				"is_preset_tare": is_preset_tare,
				"is_preset_weight": is_preset_weight,
				"weight": gross_weight,
				"log": last_pesata.weight_executed.log,
				"idUser": last_pesata.data_assigned.userId
			}
			weighing_stored_db = add_data("weighing", weighing)
			############################
			# SALVATAGGIO DEL SOGGETTO, DEL VETTORE, DELL'AUTISTA E DEL MATERIALE SE PRESENTI
			id_subject = weighers_data[instance_name][weigher_name]["data"]["data_in_execution"]["subject"]["id"]
			social_reason_subject = weighers_data[instance_name][weigher_name]["data"]["data_in_execution"]["subject"]["social_reason"]
			if not id_subject and social_reason_subject is not None:
				subject = add_anagrafic_if_not_exists(table_name="subject", name="social_reason", value=social_reason_subject)
				id_subject = subject["id"]
				weighers_data[instance_name][weigher_name]["data"]["data_in_execution"]["subject"]["id"] = id_subject
			id_vector = weighers_data[instance_name][weigher_name]["data"]["data_in_execution"]["vector"]["id"]
			social_reason_vector = weighers_data[instance_name][weigher_name]["data"]["data_in_execution"]["vector"]["social_reason"]
			if not id_vector and social_reason_vector is not None:
				vector = add_anagrafic_if_not_exists(table_name="vector", name="social_reason", value=social_reason_vector)
				id_vector = vector["id"]
				weighers_data[instance_name][weigher_name]["data"]["data_in_execution"]["vector"]["id"] = id_vector
			id_driver = weighers_data[instance_name][weigher_name]["data"]["data_in_execution"]["driver"]["id"]
			social_reason_driver = weighers_data[instance_name][weigher_name]["data"]["data_in_execution"]["driver"]["social_reason"]
			if not id_driver and social_reason_driver is not None:
				driver = add_anagrafic_if_not_exists(table_name="driver", name="social_reason", value=social_reason_driver)
				id_driver = driver["id"]
				weighers_data[instance_name][weigher_name]["data"]["data_in_execution"]["driver"]["id"] = id_driver
			id_material = weighers_data[instance_name][weigher_name]["data"]["data_in_execution"]["material"]["id"]
			description_material = weighers_data[instance_name][weigher_name]["data"]["data_in_execution"]["material"]["description"]
			if not id_material and description_material is not None:
				material = add_anagrafic_if_not_exists(table_name="material", name="description", value=description_material)
				id_material = material["id"]
			############################
			# Il tipo soggetto usato in questa pesata diventa il predefinito della pesa
			remember_weigher_type_subject(instance_name, weigher_name, weighers_data[instance_name][weigher_name]["data"]["data_in_execution"].get("typeSubject"))
			# ASSOCIAZIONE DELLA PESATA SALVATA ALLA COMBINAZIONE IN-OUT CORRETTA DELL'ACCESSO
			last_in_out = access.in_out[-1] if len(access.in_out) > 0 else None
			# PRENOTAZIONE GENERICA: ogni pesata crea il proprio in-out (come la pesata generica),
			# senza completare l'in-out precedente
			is_generic_access = access.mode == AccessMode.GENERIC
			if is_generic_access:
				last_in_out = None
			if last_in_out and not last_in_out.idWeight2:
				weight1 = last_in_out.weight1.weight
				net_weight = weight1 - gross_weight if weight1 > gross_weight else gross_weight - weight1
				die = weighers_data[instance_name][weigher_name]["data"]["data_in_execution"]
				update_data("in_out", last_in_out.id, {
					"idMaterial": id_material,
					"idWeight2": weighing_stored_db["id"],
					"net_weight": net_weight,
					"idSubject": die["subject"]["id"],
					"idVector": die["vector"]["id"],
					"idDriver": die["driver"]["id"],
					"typeSubject": TypeSubjectEnum[die["typeSubject"]] if die["typeSubject"] else None,
					"note": die.get("note"),
					"document_reference": die.get("document_reference"),
					"idCardRegistry": access.idCardRegistry,
				})
			elif last_in_out and last_in_out.idWeight2 and tare == 0 and access.number_in_out is not None:
				weight1 = last_in_out.weight2.weight
				net_weight = weight1 - gross_weight if weight1 > gross_weight else gross_weight - weight1
				add_data("in_out", {
					"idAccess": last_pesata.data_assigned.accessId,
					"idMaterial": id_material,
					"idWeight1": last_in_out.idWeight2,
					"idWeight2": weighing_stored_db["id"],
					"net_weight": net_weight,
					"idSubject": weighers_data[instance_name][weigher_name]["data"]["data_in_execution"]["subject"]["id"],
					"idVector": weighers_data[instance_name][weigher_name]["data"]["data_in_execution"]["vector"]["id"],
					"idDriver": weighers_data[instance_name][weigher_name]["data"]["data_in_execution"]["driver"]["id"],
					"typeSubject": TypeSubjectEnum[weighers_data[instance_name][weigher_name]["data"]["data_in_execution"]["typeSubject"]] if weighers_data[instance_name][weigher_name]["data"]["data_in_execution"]["typeSubject"] else None,
					"note": weighers_data[instance_name][weigher_name]["data"]["data_in_execution"].get("note"),
					"document_reference": weighers_data[instance_name][weigher_name]["data"]["data_in_execution"].get("document_reference"),
					"idCardRegistry": access.idCardRegistry,
				})
			else:
				add_data("in_out", {
					"idAccess": last_pesata.data_assigned.accessId,
					"idMaterial": id_material,
					"idWeight1": weighing_stored_db["id"] if tare == 0 else None,
					"idWeight2": weighing_stored_db["id"] if tare > 0 else None,
					"net_weight": net_weight if tare > 0 else None,
					"idSubject": weighers_data[instance_name][weigher_name]["data"]["data_in_execution"]["subject"]["id"],
					"idVector": weighers_data[instance_name][weigher_name]["data"]["data_in_execution"]["vector"]["id"],
					"idDriver": weighers_data[instance_name][weigher_name]["data"]["data_in_execution"]["driver"]["id"],
					"typeSubject": TypeSubjectEnum[weighers_data[instance_name][weigher_name]["data"]["data_in_execution"]["typeSubject"]] if weighers_data[instance_name][weigher_name]["data"]["data_in_execution"]["typeSubject"] else None,
					"note": weighers_data[instance_name][weigher_name]["data"]["data_in_execution"].get("note"),
					"document_reference": weighers_data[instance_name][weigher_name]["data"]["data_in_execution"].get("document_reference"),
					"idCardRegistry": access.idCardRegistry,
				})
			############################
			# RECUPERO L'ACCESSO CON IL NUOVO IN-OUT CREATO
			access = get_access_by_id(last_pesata.data_assigned.accessId)
			last_in_out = access.in_out[-1]
			len_in_out = len(access.in_out)
			is_generic_access = access.mode == AccessMode.GENERIC
			# La pesata di una prenotazione generica viene trattata come una generica
			# (report, stampante, copie, CSV e relè della configurazione "generic")
			is_test = access.type == TypeAccess.TEST or is_generic_access
			if is_generic_access:
				# Si chiude quando ha effettuato il numero di operazioni previsto
				is_to_close = access.number_in_out is not None and len_in_out >= access.number_in_out
			else:
				is_to_close = len_in_out == access.number_in_out and last_in_out.idWeight2 or is_test
			last_in_out.access = access
   			############################
			# CREO L'IN-OUT SUCCESSIVO PER L'ASSEGNAZIONE DEL MATERIALE SE L'ACCESSO NON E' STATO CHIUSO E HA PIU' DI UNA OPERAZIONE
			# if tare == 0 and not is_to_close and last_in_out.idWeight2 and not is_test:
			# 	add_data("in_out", {
			# 		"idAccess": access.id,
			# 		"idWeight1": last_in_out.idWeight2
			# 	})
			############################
			# AGGIORNAMENTO FINALE DELLO STATO DELL'ACCESSO
			changed = {
				"status": AccessStatus.CLOSED if is_to_close else AccessStatus.ENTERED,
				"hidden": False
			}
			updated_access = update_data("access", last_pesata.data_assigned.accessId, changed)
			access_data_json = Access(**updated_access).json()
			user_data_json = User(**user).json()
			asyncio.run(self.broadcastUpdateAnagrafic("access", {"weighing": access_data_json}))
			last_pesata.data_assigned.accessId = access_data_json
			last_pesata.data_assigned.userId = user_data_json
			############################
			# RIMUOVE LA TARGA DAL BUFFER DEL PANNELLO SE PRESENTE
			plate = access.vehicle.plate if access.vehicle else None
			if plate:
				panel_buffer = lb_config.g_config.get("panel_buffer", "")
				if plate in panel_buffer:
					panel_buffer = panel_buffer.replace(plate, "", 1).strip()
					# Rimuove spazi multipli
					panel_buffer = " ".join(panel_buffer.split())
					lb_config.g_config["panel_buffer"] = panel_buffer
					lb_config.saveconfig()
					# Invia il buffer aggiornato al pannello
					try:
						panel_config = lb_config.g_config["app_api"].get("panel", {})
						if panel_config:
							adapter = AdapterFactory.create_from_config(panel_config, validate=True)
							asyncio.run(adapter.send_message(panel_buffer))
					except Exception as e:
						pass
					# Broadcast del buffer aggiornato ai client
					asyncio.run(self.broadcastMessageAnagrafic("access", {"buffer": panel_buffer}))
			############################
			# RIMUOVE TUTTI I DATA IN ESECUZIONE E L'ID SELEZIONATO SULLA DASHBAORD
			self.deleteData(instance_name=instance_name, weigher_name=weigher_name)
			threading.Thread(target=self.Callback_DataInExecution, args=(instance_name, weigher_name)).start()
			############################
			# RECUPERA TUTTI I DATI UTILI ALLA STAMPA DEL REPORT
			node_config = lb_config.g_config["app_api"]["weighers"][instance_name]["nodes"][weigher_name]
			fallback_printer = node_config["printer_name"]
			fallback_prints = node_config["number_of_prints"]
			weighing_config = node_config["events"]["weighing"]
			reports_dir = utils.base_path_applications / lb_config.g_config["app_api"]["path_content"]  / "report"
			if is_test:
				event_type = "generic"
				generate_report = weighing_config["report"].get("generic", True)
			else:
				if tare > 0:
					event_type = "tare"
					generate_report = weighing_config["report"].get("tare", weighing_config["report"].get("out", False))
				elif last_in_out.idWeight2:
					event_type = "out"
					generate_report = weighing_config["report"]["out"]
				else:
					event_type = "in"
					generate_report = weighing_config["report"]["in"]
			printer_name = weighing_config.get("printer", {}).get(event_type) or fallback_printer
			number_of_prints = weighing_config.get("prints", {}).get(event_type) or fallback_prints
			path_pdf = lb_config.g_config['app_api']['path_pdf']
			if not path_pdf.startswith("/"):
				path_pdf = f"{base_path}/{path_pdf}"
			############################
			# SCATTA LE FOTO PRIMA DI GENERARE IL REPORT
			try:
				# FOTO SCATTATE DA ALLEGARE AL MESSAGGIO PER IL BROKER
				broker_images = []
				if weighing_stored_db:
					i = 1
					sub_folder_path = structure_folder_rule()
					path_img = f"{lb_config.g_config['app_api']['path_img']}{sub_folder_path}"
					if not path_img.startswith("/"):
						path_img = f"{base_path}/{path_img}"
					for cam_index, cam in enumerate(lb_config.g_config["app_api"]["weighers"][instance_name]["nodes"][weigher_name]["events"]["weighing"]["cams"]):
						if cam["active"]:
							# AVVISA I CLIENT (ES. VISTA 3D) CHE LA FOTOCAMERA STA SCATTANDO (FLASH),
							# ANCHE SE POI LO SCATTO NON DOVESSE RIUSCIRE
							self.broadcastRealtimeSafe(instance_name, weigher_name, {
								"weighing_flash": {"cam_indexes": [cam_index]}
							})
							image_captured_details = capture_camera_image(camera_url=cam["picture"], timeout=5)
							if image_captured_details["image"]:
								file_name = f"{i}_{last_pesata.weight_executed.pid}.png"
								save_bytes_to_file(image_captured_details["image"], file_name, path_img)
								broker_images.append((file_name, image_captured_details["image"]))
								path_name = f"{sub_folder_path}/{file_name}"
								add_data("weighing_picture", {"path_name": path_name, "idWeighing": weighing_stored_db["id"]})
								i = i + 1
								# AVVISA I CLIENT (ES. VISTA 3D) DELLO SCATTO EFFETTUATO
								self.broadcastRealtimeSafe(instance_name, weigher_name, {
									"weighing_picture": {"cam_index": cam_index, "path_name": path_name}
								})
					# Ricarica last_in_out con le foto appena salvate
					# Usa access.id (intero) perché last_pesata.data_assigned.accessId
					# è già stato sovrascritto con la stringa JSON in precedenza
					refreshed_access = get_access_by_id(access.id)
					if refreshed_access and refreshed_access.in_out:
						last_in_out = refreshed_access.in_out[-1]
						last_in_out.access = refreshed_access
				############################
				name_file, variables, report = get_data_variables(last_in_out, is_generic=is_test)
				remote_folder = lb_config.g_config["app_api"]["sync_folder"]["remote_folder"]
				pdf = None
				csv = None
				# MANDA IN STAMPA I DATI RELATIVI ALLA PESATA
				if generate_report and report:
					html = generate_html_report(reports_dir, report, v=variables.dict())
					pdf = printer.generate_pdf_from_html(html_content=html)
					if pdf:
						job_id, message1, message2 = printer.print_pdf(pdf_bytes=pdf, printer_name=printer_name, number_of_prints=number_of_prints)
						# AVVISA I CLIENT (ES. VISTA 3D) DEL REPORT GENERATO E INVIATO ALLA STAMPANTE
						self.broadcastRealtimeSafe(instance_name, weigher_name, {
							"weighing_report": {
								"printer_name": printer_name,
								"event_type": event_type,
								"in_out_id": last_in_out.id,
								"name_file": name_file,
								"printed": bool(job_id),
							}
						})
						# SALVA COPIA PDF
						if path_pdf and remote_folder:
							save_file_dir(path_pdf, name_file, pdf)
				if is_test:
					generate_csv = weighing_config.get("csv", {}).get("generic", False)
				else:
					csv_in = weighing_config["csv"]["in"]
					csv_out = weighing_config["csv"]["out"]
					csv_tare = weighing_config["csv"].get("tare", csv_out)
					if tare > 0:
						generate_csv = csv_tare
					elif last_in_out.idWeight2:
						generate_csv = csv_out
					else:
						generate_csv = csv_in
				path_csv = lb_config.g_config['app_api']['path_csv']
				if not path_csv.startswith("/"):
					path_csv = f"{base_path}/{path_csv}"
				if generate_csv and path_csv:
					# SALVA I DATI DELLA PESATA IN UN FILE CSV
					csv = generate_csv_report(variables)
					if csv:
						save_file_dir(path_csv, name_file.replace(".pdf", ".csv"), csv)
				# ACCODA LA PESATA (DATI + FOTO + REPORT) PER L'INVIO AL MESSAGE BROKER
				if weighing_stored_db:
					self.enqueueWeighingToBroker(
						instance_name=instance_name,
						weigher_name=weigher_name,
						event_type=event_type,
						last_in_out=last_in_out,
						weighing_id=weighing_stored_db["id"],
						access_id=access.id,
						reports_dir=reports_dir,
						name_file=name_file,
						variables=variables,
						report=report,
						images=broker_images,
						pdf=pdf,
						csv=csv,
					)
				# APRE E CHIUDE I RELE'
				if weighing_stored_db:
					time_between_actions = lb_config.g_config["app_api"]["weighers"][instance_name]["time_between_actions"]
					if event_type in ("in", "out"):
						self.switch_to_call_instance_weigher[instance_name][weigher_name] = event_type
						self.relay_index_tracker[instance_name][weigher_name] = 0
					else:
						for rele in lb_config.g_config["app_api"]["weighers"][instance_name]["nodes"][weigher_name]["events"]["weighing"].get("set_rele", {}).get(event_type, []):
							modope = "CLOSERELE" if rele["set"] == 0 else "OPENRELE"
							rele_status = lb_config.g_config["app_api"]["weighers"][instance_name]["nodes"][weigher_name]["rele"].get(rele["rele"], 0)
							r = md_weigher.module_weigher.setModope(instance_name=instance_name, weigher_name=weigher_name, modope=modope, port_rele=(rele["rele"], rele_status))
							lb_log.info(f"Settaggio relè {rele['rele']} in modalità {modope} con stato {rele_status} per evento {event_type}: {r}")
							time.sleep(time_between_actions)
			except Exception as _e:
				lb_log.weighing_error(f"Errore in foto/report/rele: {_e}")
		elif not last_pesata.weight_executed.executed:
			if last_pesata.data_assigned.accessId and access.hidden is True:
				# SE LA PESATA NON E' STATA ESEGUITA CORRETTAMENTE ELIMINA L'ACCESSO
				delete_data("access", last_pesata.data_assigned.accessId)
			# FUNZIONE UTILE PER ELIMINARE I DATI IN ESECUZIONE E L'ID SELEZIONATO DOPO UN PESATA AUTOMATICA NON RIUSCITA
			elif len(access.in_out) == 0 and access.hidden is False:
				self.deleteData(instance_name=instance_name, weigher_name=weigher_name)
			if last_pesata.data_assigned.mode == "AUTOMATIC":
				self.Fallback_Weighing(instance_name=instance_name, weigher_name=weigher_name, data_assigned=last_pesata.data_assigned)
		# AVVISA GLI UTENTI COLLEGATI ALLA DASHBOARD CHE HA FINITO DI EFFETTUARE IL PROCESSO DI PESATURA CON IL RELATIVO MESSAGIO
		weight = last_pesata.dict()
		asyncio.run(weighers_data[instance_name][weigher_name]["sockets"].manager_realtime.broadcast(weight))
		for instance in weighers_data:
			for weigher in weighers_data[instance]:
				weight = {"access": {}}
				asyncio.run(weighers_data[instance][weigher]["sockets"].manager_realtime.broadcast(weight))

	def enqueueWeighingToBroker(self, instance_name, weigher_name, event_type, last_in_out, weighing_id, access_id, reports_dir, name_file, variables, report, images, pdf, csv):
		# Accoda la pesata per il message broker senza interrompere il flusso della pesata in caso di errore
		try:
			broker = md_message_broker.module_message_broker
			if broker is None or broker.config is None:
				return
			# Se il report/CSV non sono stati generati per la stampa li genera comunque per il broker
			if broker.config.include_pdf and not pdf and report:
				html = generate_html_report(reports_dir, report, v=variables.dict())
				pdf = printer.generate_pdf_from_html(html_content=html)
			if broker.config.include_csv and not csv:
				csv = generate_csv_report(variables)
			name_file = name_file or f"weighing_{weighing_id}.pdf"
			md_message_broker.enqueue_weighing(
				instance_name=instance_name,
				weigher_name=weigher_name,
				event_type=event_type,
				weighing=variables.model_dump(mode="json"),
				images=images,
				pdf=(name_file, pdf) if pdf else None,
				csv=(name_file.replace(".pdf", ".csv"), csv) if csv else None,
				ids={
					"weighing_id": weighing_id,
					"in_out_id": last_in_out.id,
					"access_id": access_id,
				},
			)
		except Exception as e:
			lb_log.weighing_error(f"Errore accodamento pesata al message broker: {e}")

	def broadcastRealtimeSafe(self, instance_name: str, weigher_name: str, message: dict):
		# Invia un messaggio sul websocket realtime senza interrompere il flusso della pesata in caso di errore
		try:
			asyncio.run(weighers_data[instance_name][weigher_name]["sockets"].manager_realtime.broadcast(message))
		except Exception as e:
			lb_log.warning(f"Broadcast realtime non riuscito: {e}")

	async def broadcastRealtimeAsync(self, instance_name: str, weigher_name: str, message: dict):
		# Come broadcastRealtimeSafe, ma da usare dentro funzioni async (event loop già attivo)
		try:
			await weighers_data[instance_name][weigher_name]["sockets"].manager_realtime.broadcast(message)
		except Exception as e:
			lb_log.warning(f"Broadcast realtime non riuscito: {e}")

	def Fallback_Weighing(self, instance_name: str, weigher_name: str, data_assigned: DataAssignedDTO):
		# asyncio.run(weighers_data[instance_name][weigher_name]["sockets"].manager_realtime.broadcast(weight))
		# asyncio.run(self.WeighingByIdentify(request=None, identify_dto=IdentifyDTO(identify=last_pesata.data_assigned.identify_code), instance=InstanceNameWeigherDTO(instance_name=instance_name, weigher_name=weigher_name)))
		asyncio.run(weighers_data[instance_name][weigher_name]["sockets"].manager_realtime.broadcast({"cam_message": "Pesatura automatica non risucita, ritento..."}))
		asyncio.run(self.WeighingByIdentify(request=None, identify_dto=IdentifyDTO(identify=data_assigned.identify_code), instance=InstanceNameWeigherDTO(instance_name=instance_name, weigher_name=weigher_name), token=data_assigned.token, notify_identify_code=False))

	async def WeighingByIdentify(self, request: Request, identify_dto: IdentifyDTO, instance: InstanceNameWeigherDTO = Depends(get_query_params_name_node), token: str = None, notify_identify_code: bool = True):
		# Apertura del file in modalità scrittura
		with open("output.txt", "w", encoding="utf-8") as file:
			file.write(identify_dto.identify)
		print("File creato con successo!")
		response = get_user(token=token)
		if hasattr(response, "status_code"):
			return response
		if not request:
			request = Request({
				"type": "http",
				"headers": [],
				"client": (response.username, response.level)
			})
		request.state.user = response
		mode = lb_config.g_config["app_api"]["mode"]
		show_message = True
		error_message = None
		success_message = None
		access = None
		proc = {
			"instance_name": instance.instance_name,
			"weigher_name": instance.weigher_name,
			"identify": identify_dto.identify
		}
		existing_proc = next(
			(p for p in self.automatic_weighing_process if p["instance_name"] == instance.instance_name and p["weigher_name"] == instance.weigher_name),
			None
		)
		identify = identify_dto.identify
		card_number = get_data_by_attribute("card-registry", "code", identify)
		if card_number:
			identify = card_number["number"]
		cam_message = identify + f" ricevuto da {request.client.host}"
		if existing_proc:
			show_message = False
			error_message = f"Pesatura automatica già in esecuzione sulla pesa '{instance.weigher_name}' con identify '{existing_proc['identify']}'."
		elif len(identify_dto.identify) < 5:
			show_message = False
			error_message = "L'identificativo deve essere di almeno 5 caratteri"
		elif mode == "MANUALLY":
			show_message = False
			error_message = f"Modalità automatica disattiva. Tentativo di pesatura {cam_message} bloccato"
		else:
			if notify_identify_code:
				await weighers_data[instance.instance_name][instance.weigher_name]["sockets"].manager_realtime.broadcast({"cam_message": cam_message, "cam_is_error": False})
			weigher = md_weigher.module_weigher.getInstanceWeigher(instance_name=instance.instance_name, weigher_name=instance.weigher_name)[instance.instance_name]
			division = weigher["division"]
			take_of_weight_on_startup = weigher["take_of_weight_on_startup"]
			take_of_weight_before_weighing = weigher["take_of_weight_before_weighing"]
			if identify_dto.rele is not None:
				reles = lb_config.g_config["app_api"]["weighers"][instance.instance_name]["nodes"][instance.weigher_name]["rele"]
				min_weight = lb_config.g_config["app_api"]["weighers"][instance.instance_name]["nodes"][instance.weigher_name]["min_weight"]
				realtime = md_weigher.module_weigher.getRealtime(instance_name=instance.instance_name, weigher_name=instance.weigher_name)
				if identify_dto.rele not in reles:
					error_message = f"Relè '{identify_dto.rele}' non trovato nella configurazione"
				elif realtime.gross_weight != "" and float(realtime.gross_weight) >= min_weight:
					show_message = False
					error_message = f"Il peso deve essere inferiore di {min_weight} kg"
				else:
					access = get_access_by_identify_if_not_closed(identify=identify_dto.identify)
					if not access:
						error_message = f"Nessun accesso attivo trovato per '{identify_dto.identify}'"
					else:
						self.automatic_weighing_process.append(proc)
						_, _, rele_error = md_weigher.module_weigher.setModope(
							instance_name=instance.instance_name,
							weigher_name=instance.weigher_name,
							modope="OPENRELE",
							port_rele=(identify_dto.rele, reles[identify_dto.rele])
						)
						self.automatic_weighing_process = [
							p for p in self.automatic_weighing_process
							if not (
								p["instance_name"] == instance.instance_name and
								p["weigher_name"] == instance.weigher_name and
								p["identify"] == identify_dto.identify
							)
						]
						if rele_error:
							error_message = rele_error
						else:
							success_message = f'Relè "{identify_dto.rele}" attivo per "{identify}"'
							if identify_dto.timeout is not None:
								await asyncio.sleep(identify_dto.timeout)
								md_weigher.module_weigher.setModope(
									instance_name=instance.instance_name,
									weigher_name=instance.weigher_name,
									modope="CLOSERELE",
									port_rele=(identify_dto.rele, reles[identify_dto.rele])
								)
							success_message = success_message + " per " + str(identify_dto.timeout) + " secondi" if identify_dto.timeout else success_message
			elif take_of_weight_on_startup is True:
				error_message = "Scaricare la pesa dopo l'avvio del programma"
			elif take_of_weight_before_weighing is True:
				error_message = "Scaricare la pesa prima di eseguire nuova pesata"
			else:
				access = get_access_by_identify_if_uncomplete(identify=identify_dto.identify)
				realtime = md_weigher.module_weigher.getRealtime(instance_name=instance.instance_name, weigher_name=instance.weigher_name)
				min_weight = lb_config.g_config["app_api"]["weighers"][instance.instance_name]["nodes"][instance.weigher_name]["min_weight"]
				if realtime.gross_weight == "" or realtime.gross_weight != "" and float(realtime.gross_weight) < min_weight:
					error_message = f"Il peso deve essere maggiore di {min_weight} kg"
				elif access:
					current_weigher_data = self.getData(instance_name=instance.instance_name, weigher_name=instance.weigher_name)
					# Il tipo di gestione (transito o pesata) dipende SOLO dalla modalità dell'accesso,
					# anche se l'accesso è già selezionato (es. nuovo tentativo dopo una pesata automatica fallita).
					# Prima veniva calcolato solo alla prima selezione: al nuovo tentativo restava None e una
					# pesata con tara preimpostata veniva gestita come transito, aprendo i relè dell'entrata.
					is_transit = access.get("mode") == AccessMode.TRANSIT
					set_preset_tare_if_exists = not is_transit
					if current_weigher_data["id_selected"]["id"] != access["id"]:
						await self.DeleteData(instance=instance)
						try:
							data_dto = DataDTO(**{"id_selected": {"id": access["id"]}})
							need_to_confirm = True if mode == "SEMIAUTOMATIC" and set_preset_tare_if_exists else False
							await self.SetData(request=None, data_dto=data_dto, instance=instance, need_to_confirm=need_to_confirm, set_preset_tare_if_exists=set_preset_tare_if_exists)
						except Exception as e:
							error_message = getattr(e, "detail", str(e))
					elif set_preset_tare_if_exists:
						# Accesso già selezionato: reinvia la tara preimpostata del mezzo (come farebbe SetData),
						# perché dopo una pesata fallita l'indicatore potrebbe non averla più
						selected_data = self.getData(instance_name=instance.instance_name, weigher_name=instance.weigher_name)
						vehicle_tare = selected_data["data_in_execution"]["vehicle"]["tare"]
						if selected_data["id_selected"]["weight1"] is None and vehicle_tare is not None:
							md_weigher.module_weigher.setModope(instance_name=instance.instance_name, weigher_name=instance.weigher_name, modope="PRESETTARE", presettare=vehicle_tare)
					if not error_message:
						self.automatic_weighing_process.append(proc)
						if not set_preset_tare_if_exists:
							async def handleTransit():
								timeout = lb_config.g_config["app_api"]["weighers"][instance.instance_name]["connection"]["timeout"]
								time_between_actions = lb_config.g_config["app_api"]["weighers"][instance.instance_name]["time_between_actions"]
								data = weighers_data[instance.instance_name][instance.weigher_name]["data"]
								tare = data["data_in_execution"]["vehicle"]["tare"]
								weight1 = data["id_selected"]["weight1"]
								stable = 0
								while True:
									await asyncio.sleep(time_between_actions)
									timeout = timeout - time_between_actions
									current_weigher_data = self.getData(instance_name=instance.instance_name, weigher_name=instance.weigher_name)
									modope = md_weigher.module_weigher.getModope(instance_name=instance.instance_name, weigher_name=instance.weigher_name)
									current_modope = md_weigher.module_weigher.getCurrentModope(instance_name=instance.instance_name, weigher_name=instance.weigher_name)
									realtime = md_weigher.module_weigher.getRealtime(instance_name=instance.instance_name, weigher_name=instance.weigher_name)
									current_tare = realtime.tare.replace("PT", "").replace(" ",  "")
									m = modope if request is not None else current_modope
									if modope != "PRESETTARE" and current_modope != "PRESETTARE":
										if current_weigher_data["id_selected"]["id"] != access["id"]:
											error_message = f"Pesatura automatica interrotta. Accesso con '{identify_dto.identify}' deselezionato."
											await self.DeleteData(instance=instance)
											await weighers_data[instance.instance_name][instance.weigher_name]["sockets"].manager_realtime.broadcast({"error_message": error_message})
											break
										elif realtime.gross_weight == "" or realtime.gross_weight != "" and float(realtime.gross_weight) < min_weight:
											error_message = f"Pesatura automatica interrotta. Il peso deve essere maggiore di {min_weight} kg."
											await self.DeleteData(instance=instance)
											await weighers_data[instance.instance_name][instance.weigher_name]["sockets"].manager_realtime.broadcast({"error_message": error_message})
											break
										elif realtime.gross_weight != "" and float(realtime.gross_weight) >= min_weight:
											if realtime.status == "ST":
												if stable == 3:
													status_modope, command_executed, error_message = None, None, None
													auto_direction = "out" if weight1 else "in"
													for rele in lb_config.g_config["app_api"]["weighers"][instance.instance_name]["nodes"][instance.weigher_name]["events"]["weighing"].get("set_rele", {}).get(auto_direction, []):
														modope = "CLOSERELE" if rele["set"] == 0 else "OPENRELE"
														rele_status = lb_config.g_config["app_api"]["weighers"][instance.instance_name]["nodes"][instance.weigher_name]["rele"].get(rele["rele"], 0)
														status_modope, command_executed, error_message = md_weigher.module_weigher.setModope(instance_name=instance.instance_name, weigher_name=instance.weigher_name, modope=modope, port_rele=(rele["rele"], rele_status))
														if error_message:
															error_message = f"Errore nel settaggio del rele: {error_message}. Ritento."
															await weighers_data[instance.instance_name][instance.weigher_name]["sockets"].manager_realtime.broadcast({"error_message": error_message})
															break
													if not error_message:
														success_message = f'Transito con "{identify_dto.identify}" completato con successo.'
														await weighers_data[instance.instance_name][instance.weigher_name]["sockets"].manager_realtime.broadcast({"message": success_message})
														await self.DeleteData(instance=instance)
														break
												else:
													stable = stable + 1
											else:
												stable = 0
								# Rimuovi il processo dalla lista in modo sicuro
								self.automatic_weighing_process = [
									p for p in self.automatic_weighing_process
									if not (
										p["instance_name"] == instance.instance_name and
										p["weigher_name"] == instance.weigher_name and
										p["identify"] == identify_dto.identify
									)
								]
							threading.Thread(target=lambda: asyncio.run(handleTransit())).start()
							success_message = "Gestione transito presa in carico."
						elif mode == "AUTOMATIC":
							async def handleAutomatic():
								data = weighers_data[instance.instance_name][instance.weigher_name]["data"]
								tare = data["data_in_execution"]["vehicle"]["tare"]
								weight1 = data["id_selected"]["weight1"]
								timeout = lb_config.g_config["app_api"]["weighers"][instance.instance_name]["connection"]["timeout"]
								time_between_actions = lb_config.g_config["app_api"]["weighers"][instance.instance_name]["time_between_actions"]
								stable = 0
								while True:
									await asyncio.sleep(time_between_actions)
									timeout = timeout - time_between_actions
									current_weigher_data = self.getData(instance_name=instance.instance_name, weigher_name=instance.weigher_name)
									modope = md_weigher.module_weigher.getModope(instance_name=instance.instance_name, weigher_name=instance.weigher_name)
									current_modope = md_weigher.module_weigher.getCurrentModope(instance_name=instance.instance_name, weigher_name=instance.weigher_name)
									realtime = md_weigher.module_weigher.getRealtime(instance_name=instance.instance_name, weigher_name=instance.weigher_name)
									current_tare = realtime.tare.replace("PT", "").replace(" ",  "")
									m = modope if request is not None else current_modope
									if modope != "PRESETTARE" and current_modope != "PRESETTARE":
										if current_weigher_data["id_selected"]["id"] != access["id"]:
											error_message = f"Pesatura automatica interrotta. Accesso con '{identify_dto.identify}' deselezionato."
											await self.DeleteData(instance=instance)
											await weighers_data[instance.instance_name][instance.weigher_name]["sockets"].manager_realtime.broadcast({"error_message": error_message})
											break
										if weight1 is None and current_tare != "" and tare is not None and abs(float(current_tare) - float(tare)) > division and set_preset_tare_if_exists:
											if current_tare == "0":
												if timeout >= 0:
													message = f"Impostando la tara per la pesatura automatica."
													await weighers_data[instance.instance_name][instance.weigher_name]["sockets"].manager_realtime.broadcast({"message": message})
											elif timeout >= 0:
												error_message = f"Pesatura automatica interrotta. La tara di {tare} kg non è stata impostata correttamente."
												await self.DeleteData(instance=instance)
												await weighers_data[instance.instance_name][instance.weigher_name]["sockets"].manager_realtime.broadcast({"error_message": error_message})
												break
										elif realtime.gross_weight == "" or realtime.gross_weight != "" and float(realtime.gross_weight) < min_weight:
											error_message = f"Pesatura automatica interrotta. Il peso deve essere maggiore di {min_weight} kg."
											await self.DeleteData(instance=instance)
											await weighers_data[instance.instance_name][instance.weigher_name]["sockets"].manager_realtime.broadcast({"error_message": error_message})
											break
										elif realtime.gross_weight != "" and float(realtime.gross_weight) >= min_weight:
											if realtime.status == "ST":
												if stable == 3:
													data_assigned = DataAssignedDTO(**{"accessId": access["id"], "userId": request.state.user.id, "mode": "AUTOMATIC", "token": token, "identify_code": identify_dto.identify})
													status_modope, command_executed, error_message = md_weigher.module_weigher.setModope(
														instance_name=instance.instance_name, 
														weigher_name=instance.weigher_name, 
														modope="WEIGHING", 
														data_assigned=data_assigned)
													if error_message:
														error_message = f"Errore nella pesatura automatica: {error_message}. Ritento."
														await weighers_data[instance.instance_name][instance.weigher_name]["sockets"].manager_realtime.broadcast({"error_message": error_message})
													if command_executed:
														break
												else:
													stable = stable + 1
											else:
												stable = 0
								# Rimuovi il processo dalla lista in modo sicuro
								self.automatic_weighing_process = [
									p for p in self.automatic_weighing_process
									if not (
										p["instance_name"] == instance.instance_name and
										p["weigher_name"] == instance.weigher_name and
										p["identify"] == identify_dto.identify
									)
								]
							threading.Thread(target=lambda: asyncio.run(handleAutomatic())).start()
							success_message = "Pesatura automatica presa in carico."
						elif mode == "SEMIAUTOMATIC":
							async def handleSemiautomatic():
								data = weighers_data[instance.instance_name][instance.weigher_name]["data"]
								tare = data["data_in_execution"]["vehicle"]["tare"]
								weight1 = data["id_selected"]["weight1"]
								timeout = lb_config.g_config["app_api"]["weighers"][instance.instance_name]["connection"]["timeout"]
								time_between_actions = lb_config.g_config["app_api"]["weighers"][instance.instance_name]["time_between_actions"]
								stable = 0
								while True:
									await asyncio.sleep(time_between_actions)
									timeout = timeout - time_between_actions
									current_weigher_data = self.getData(instance_name=instance.instance_name, weigher_name=instance.weigher_name)
									modope = md_weigher.module_weigher.getModope(instance_name=instance.instance_name, weigher_name=instance.weigher_name)
									current_modope = md_weigher.module_weigher.getCurrentModope(instance_name=instance.instance_name, weigher_name=instance.weigher_name)
									realtime = md_weigher.module_weigher.getRealtime(instance_name=instance.instance_name, weigher_name=instance.weigher_name)
									current_tare = realtime.tare.replace("PT", "").replace(" ",  "")
									m = modope if request is not None else current_modope

									if modope != "PRESETTARE" and current_modope != "PRESETTARE":
										if current_weigher_data["id_selected"]["id"] != access["id"]:
											break
										if weight1 is None and current_tare != "" and tare is not None and abs(float(current_tare) - float(tare)) > division and set_preset_tare_if_exists:
											if current_tare == "0":
												if timeout >= 0:
													message = f"Impostando la tara per la pesatura semiautomatica."
													await weighers_data[instance.instance_name][instance.weigher_name]["sockets"].manager_realtime.broadcast({"message": message})
											elif timeout >= 0:
												error_message = f"Pesatura semiautomatica interrotta. La tara di {tare} kg non è stata impostata correttamente."
												await self.DeleteData(instance=instance)
												await weighers_data[instance.instance_name][instance.weigher_name]["sockets"].manager_realtime.broadcast({"error_message": error_message})
												break
										elif realtime.gross_weight == "" or realtime.gross_weight != "" and float(realtime.gross_weight) < min_weight:
											error_message = f"Pesatura semiautomatica interrotta. Il peso deve essere maggiore di {min_weight} kg."
											await self.DeleteData(instance=instance)
											await weighers_data[instance.instance_name][instance.weigher_name]["sockets"].manager_realtime.broadcast({"error_message": error_message})
											break
										elif realtime.gross_weight != "" and float(realtime.gross_weight) >= min_weight:
											if realtime.status == "ST":
												stable += 1
											else:
												stable = 0
								# Rimuovi il processo dalla lista in modo sicuro
								self.automatic_weighing_process = [
									p for p in self.automatic_weighing_process
									if not (
										p["instance_name"] == instance.instance_name and
										p["weigher_name"] == instance.weigher_name and
										p["identify"] == identify_dto.identify
									)
								]
							threading.Thread(target=lambda: asyncio.run(handleSemiautomatic())).start()
							show_message = False
							success_message = "Pesatura semiautomatica in attesa di conferma dall'operatore."
				else:
					error_message = f'Prenotazione con "{identify}" non esistente.'
		if show_message:
			if error_message:
				error_message = cam_message + f" - {error_message}"
				await weighers_data[instance.instance_name][instance.weigher_name]["sockets"].manager_realtime.broadcast({"cam_message": error_message, "cam_is_error": True})
			elif success_message:
				success_message = cam_message + f" - {success_message}"
				if notify_identify_code:
					await weighers_data[instance.instance_name][instance.weigher_name]["sockets"].manager_realtime.broadcast({"cam_message": success_message, "cam_is_error": False})
		return {
			"message": error_message or success_message,
			"is_error": bool(error_message),
			"access_id": access["id"] if access else None,
			"identify_dto": identify_dto
		}

	def Callback_WeighingByIdentify(self, instance_name: str, weigher_name: str, identify: str):
		instance = InstanceNameWeigherDTO(instance_name=instance_name, weigher_name=weigher_name)
		identify_dto = IdentifyDTO(identify=identify)
		user = get_data_by_attribute("user", "username", "terminal")
		user["date_created"] = user["date_created"].isoformat()
		token = create_access_token(user)      

		def run_in_thread():
			asyncio.run(self.WeighingByIdentify(request=None, instance=instance, identify_dto=identify_dto, token=token))

		thread = threading.Thread(target=run_in_thread)
		thread.start()

	def Callback_WeighingTerminal(self, instance_name: str, weigher_name: str, weight_terminal: WeightTerminal):
		if lb_config.g_config["app_api"]["use_recordings"]:
			id = None
			weighing_terminal = None
			y1 = "Y" if weight_terminal.date1 and len(weight_terminal.date1.split("/")[-1]) == 4 else "y"
			y2 = "Y" if weight_terminal.date2 and len(weight_terminal.date2.split("/")[-1]) == 4 else "y"
			if weight_terminal.type == "2":
				weighing_terminal = get_data_by_attributes("weighing-terminal", {
					"id_terminal": weight_terminal.id,
					"pid1": weight_terminal.pid1
				})
				id = weighing_terminal["id"] if weighing_terminal else None
				if not id:
					weighing_terminal = get_data_by_attributes("weighing-terminal", {
						"id_terminal": weight_terminal.id,
						"pid2": None,
						"plate": weight_terminal.plate or None,
						"datetime1": datetime.strptime(f"{weight_terminal.date1} {weight_terminal.time1}", f"%d/%m/%{y1} %H:%M") if weight_terminal.date1 and weight_terminal.time1 else None
					})
					id = weighing_terminal["id"] if weighing_terminal else None
			if not id:
				data = add_data("weighing-terminal", {
					"id_terminal": weight_terminal.id or None,
					"bil": weight_terminal.bil or None,
					"badge": weight_terminal.badge or None,
					"plate": weight_terminal.plate or None,
					"customer": weight_terminal.customer or None,
					"supplier": weight_terminal.supplier or None,
					"material": weight_terminal.material or None,
					"notes1": weight_terminal.notes1 or None,
					"notes2": weight_terminal.notes2 or None,
					"datetime1": datetime.strptime(f"{weight_terminal.date1} {weight_terminal.time1}", f"%d/%m/%{y1} %H:%M") if weight_terminal.date1 and weight_terminal.time1 else None,
					"date1": datetime.strptime(weight_terminal.date1, f"%d/%m/%{y1}").date() if weight_terminal.date1 else None,
					"time1": datetime.strptime(weight_terminal.time1, "%H:%M").time().strftime("%H:%M") if weight_terminal.time1 else None,
					"datetime2": datetime.strptime(f"{weight_terminal.date2} {weight_terminal.time2}", f"%d/%m/%{y2} %H:%M") if weight_terminal.date2 and weight_terminal.time2 else None,
					"date2": datetime.strptime(weight_terminal.date2, f"%d/%m/%{y2}").date() if weight_terminal.date2 else None,
					"time2": datetime.strptime(weight_terminal.time2, "%H:%M").time().strftime("%H:%M") if weight_terminal.time2 else None,
					"prog1": weight_terminal.prog1 or None,
					"prog2": weight_terminal.prog2 or None,
					"pid1": weight_terminal.pid1 or None,
					"pid2": weight_terminal.pid2 or None,
					"weight1": float(weight_terminal.weight1) if weight_terminal.weight1 and ("," in weight_terminal.weight1 or "." in weight_terminal.weight1) else int(weight_terminal.weight1) if weight_terminal.weight1 else None,
					"weight2": float(weight_terminal.weight2) if weight_terminal.weight2 and ("," in weight_terminal.weight2 or "." in weight_terminal.weight2) else int(weight_terminal.weight2) if weight_terminal.weight2 else None,
					"net_weight": float(weight_terminal.net_weight) if weight_terminal.net_weight and ("," in weight_terminal.net_weight or "." in weight_terminal.net_weight) else int(weight_terminal.net_weight) if weight_terminal.net_weight else None,
				})
				del data["datetime1"]
				del data["datetime2"]
				del data["date_created"]
				asyncio.run(self.broadcastAddAnagrafic("weighing-terminal", {"weighing-terminal": data}))
			else:
				update_weighing_data = {
					"type": weight_terminal.type,
					"notes2": weight_terminal.notes2 or None,
					"datetime2": datetime.strptime(f"{weight_terminal.date2} {weight_terminal.time2}", f"%d/%m/%{y2} %H:%M") if weight_terminal.date2 and weight_terminal.time2 else None,
					"date2": datetime.strptime(weight_terminal.date2, f"%d/%m/%{y2}").date() if weight_terminal.date2 else None,
					"time2": datetime.strptime(weight_terminal.time2, "%H:%M").time().strftime("%H:%M") if weight_terminal.time2 else None,
					"prog2": weight_terminal.prog2 or None,
					"pid2": weight_terminal.pid2 or None,
					"weight2": float(weight_terminal.weight2) if weight_terminal.weight2 and ("," in weight_terminal.weight2 or "." in weight_terminal.weight2) else int(weight_terminal.weight2) if weight_terminal.weight2 else None,
					"net_weight": float(weight_terminal.net_weight) if weight_terminal.net_weight and ("," in weight_terminal.net_weight or "." in weight_terminal.net_weight) else int(weight_terminal.net_weight) if weight_terminal.net_weight else None,
				}
				if weight_terminal.badge and weight_terminal.badge != weighing_terminal["badge"]:
					update_weighing_data["badge"] = weight_terminal.badge
				if weight_terminal.plate and weight_terminal.plate != weighing_terminal["plate"]:
					update_weighing_data["plate"] = weight_terminal.plate
				if weight_terminal.customer and weight_terminal.customer != weighing_terminal["customer"]:
					update_weighing_data["customer"] = weight_terminal.customer
				if weight_terminal.supplier and weight_terminal.supplier != weighing_terminal["supplier"]:
					update_weighing_data["supplier"] = weight_terminal.supplier
				if weight_terminal.material and weight_terminal.material != weighing_terminal["material"]:
					update_weighing_data["material"] = weight_terminal.material
				if weight_terminal.notes1 and weight_terminal.notes1 != weighing_terminal["notes1"]:
					update_weighing_data["notes1"] = weight_terminal.notes1
				if weight_terminal.notes2 and weight_terminal.notes2 != weighing_terminal["notes2"]:
					update_weighing_data["notes2"] = weight_terminal.notes2
				data = update_data("weighing-terminal", id, update_weighing_data)
				del data["datetime1"]
				del data["datetime2"]
				del data["date_created"]
				asyncio.run(self.broadcastUpdateAnagrafic("weighing-terminal", {"weighing-terminal": data}))
			message = {
				"message": f"Pesata eseguita da terminale! Pid: {weight_terminal.pid2 or weight_terminal.pid1}"
			}
			asyncio.run(weighers_data[instance_name][weigher_name]["sockets"].manager_realtime.broadcast(message))

	def Callback_TarePTareZero(self, instance_name: str, weigher_name: str, ok_value: str):
		asyncio.run(weighers_data[instance_name][weigher_name]["sockets"].manager_realtime.broadcast({"command_executed": ok_value}))

	def Callback_DataInExecution(self, instance_name, weigher_name):
		try:
			if asyncio.get_event_loop().is_running():
				asyncio.create_task(weighers_data[instance_name][weigher_name]["sockets"].manager_realtime.broadcast(self.getData(instance_name=instance_name, weigher_name=weigher_name)))
			else:
				loop = asyncio.get_event_loop()
				loop.run_until_complete(weighers_data[instance_name][weigher_name]["sockets"].manager_realtime.broadcast(self.getData(instance_name=instance_name, weigher_name=weigher_name)))
		except Exception:
			asyncio.run(weighers_data[instance_name][weigher_name]["sockets"].manager_realtime.broadcast(self.getData(instance_name=instance_name, weigher_name=weigher_name)))

	def Callback_ActionInExecution(self, instance_name: str, weigher_name: str, action_in_execution: str):
		result = {"command_in_executing": action_in_execution}
		try:
			if asyncio.get_event_loop().is_running():
				asyncio.create_task(weighers_data[instance_name][weigher_name]["sockets"].manager_realtime.broadcast(result))
			else:
				loop = asyncio.get_event_loop()
				loop.run_until_complete(weighers_data[instance_name][weigher_name]["sockets"].manager_realtime.broadcast(result))
		except Exception as e:
			asyncio.run(weighers_data[instance_name][weigher_name]["sockets"].manager_realtime.broadcast(result))
		
	def Callback_Rele(self, instance_name: str, weigher_name: str, port_rele: tuple):
		lb_log.warning(f"Callback_Rele: {port_rele}")
		key, value = port_rele
		result = {key: value}
		lb_config.g_config["app_api"]["weighers"][instance_name]["nodes"][weigher_name]["rele"][key] = value
		lb_config.saveconfig()
		try:
			if asyncio.get_event_loop().is_running():
				asyncio.create_task(weighers_data[instance_name][weigher_name]["sockets"].manager_realtime.broadcast(result))
				asyncio.create_task(weighers_data[instance_name][weigher_name]["sockets"].manager_diagnostic.broadcast(result))
			else:
				loop = asyncio.get_event_loop()
				loop.run_until_complete(weighers_data[instance_name][weigher_name]["sockets"].manager_realtime.broadcast(result))
				loop.run_until_complete(weighers_data[instance_name][weigher_name]["sockets"].manager_diagnostic.broadcast(result))
		except RuntimeError:
			asyncio.run(weighers_data[instance_name][weigher_name]["sockets"].manager_realtime.broadcast(result))
			asyncio.run(weighers_data[instance_name][weigher_name]["sockets"].manager_diagnostic.broadcast(result))
   
	def Callback_Message(self, instance_name: str, weigher_name: str, message: str):
		result = {"message": message}
		try:
			if asyncio.get_event_loop().is_running():
				asyncio.create_task(weighers_data[instance_name][weigher_name]["sockets"].manager_realtime.broadcast(result))
			else:
				loop = asyncio.get_event_loop()
				loop.run_until_complete(weighers_data[instance_name][weigher_name]["sockets"].manager_realtime.broadcast(result))
		except RuntimeError:
			asyncio.run(weighers_data[instance_name][weigher_name]["sockets"].manager_realtime.broadcast(result))

	def Callback_Log(self, instance_name: str, weigher_name: str, log: str):
		result = {"log": log}
		asyncio.run(weighers_data[instance_name][weigher_name]["sockets"].manager_log.broadcast(result))