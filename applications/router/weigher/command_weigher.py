from fastapi import APIRouter, Depends, WebSocket, HTTPException, Request
from applications.utils.utils_auth import create_access_token
from applications.utils.utils_weigher import InstanceNameWeigherDTO, get_query_params_name_node
from modules.md_database.functions.get_data_by_attribute import get_data_by_attribute
import modules.md_weigher.md_weigher as md_weigher
from typing import Optional
import asyncio
from applications.router.weigher.data import DataRouter
import libs.lb_config as lb_config
from applications.router.weigher.manager_weighers_data import weighers_data
from applications.router.anagrafic.access import AccessRouter
from modules.md_database.md_database import TypeAccess, AccessMode, AccessStatus, TypeSubjectEnum
from modules.md_database.functions.get_access_by_id import get_access_by_id
from modules.md_database.interfaces.access import AddAccessDTO, SetAccessDTO
from applications.router.weigher.dto import IdentifyDTO, DataDTO, DataToStoreDTO
from modules.md_database.functions.get_access_by_identify_if_uncomplete import get_access_by_identify_if_uncomplete
from modules.md_database.functions.add_data import add_data
from modules.md_database.functions.update_data import update_data
from modules.md_database.functions.get_in_out_by_id import get_in_out_by_id
from applications.middleware.auth import get_user
import threading
from applications.router.weigher.manager_weighers_data import weighers_data
from applications.router.weigher.types import DataAssignedDTO
import datetime as dt
import applications.utils.utils as utils
from applications.utils.utils_report import get_data_variables, generate_html_report, generate_csv_report, save_file_dir
from libs.lb_printer import printer
from applications.router.weigher.types import Data
from libs.lb_utils import base_path

class CommandWeigherRouter(DataRouter, AccessRouter):
	def __init__(self):
		super().__init__()

		self.router_action_weigher = APIRouter()
		self.url_weighing_auto = '/weighing/auto'

		self.router_action_weigher.add_api_route('/realtime', self.StartRealtime, methods=['GET'])
		self.router_action_weigher.add_api_route('/diagnostic', self.StartDiagnostic, methods=['GET'])
		self.router_action_weigher.add_api_route('/stop-all-command', self.StopAllCommand, methods=['GET'])
		self.router_action_weigher.add_api_route('/weighing-without-pid', self.WeighingWithoutPid, methods=['POST'])
		self.router_action_weigher.add_api_route('/print', self.Generic, methods=['GET'])
		self.router_action_weigher.add_api_route('/in', self.Weight1, methods=['POST'])
		self.router_action_weigher.add_api_route('/out', self.Weight2, methods=['POST'])
		self.router_action_weigher.add_api_route(self.url_weighing_auto, self.WeighingByIdentify, methods=['POST'])
		self.router_action_weigher.add_api_route('/tare', self.Tare, methods=['GET'])
		self.router_action_weigher.add_api_route('/tare/preset', self.PresetTare, methods=['GET'])
		self.router_action_weigher.add_api_route('/zero', self.Zero, methods=['GET'])
		self.router_action_weigher.add_api_route('/rele', self.Rele, methods=['GET'])

		self.router_action_weigher.add_api_websocket_route('/realtime', self.websocket_endpoint_realtime)
		self.router_action_weigher.add_api_websocket_route('/diagnostic', self.websocket_endpoint_diagnostic)
		self.router_action_weigher.add_api_websocket_route('/log', self.websocket_endpoint_log)

	async def StartRealtime(self, instance: InstanceNameWeigherDTO = Depends(get_query_params_name_node)):
		status_modope, command_executed, error_message = md_weigher.module_weigher.setModope(instance_name=instance.instance_name, weigher_name=instance.weigher_name, modope="REALTIME")

		return {
			"instance": instance,
			"command_details": {
				"status_modope": status_modope,
				"command_executed": command_executed,
				"error_message": error_message
			}
		}

	async def StartDiagnostic(self, instance: InstanceNameWeigherDTO = Depends(get_query_params_name_node)):
		status_modope, command_executed, error_message = md_weigher.module_weigher.setModope(instance_name=instance.instance_name, weigher_name=instance.weigher_name, modope="DIAGNOSTIC")
		return {
			"instance": instance,
			"command_details": {
				"status_modope": status_modope,
				"command_executed": command_executed,
				"error_message": error_message
			}
		}

	async def StopAllCommand(self, instance: InstanceNameWeigherDTO = Depends(get_query_params_name_node)):
		status_modope, command_executed, error_message = md_weigher.module_weigher.setModope(instance_name=instance.instance_name, weigher_name=instance.weigher_name, modope="OK")
		return {
			"instance": instance,
			"command_details": {
				"status_modope": status_modope,
				"command_executed": command_executed,
				"error_message": error_message
			}
		}

	async def WeighingWithoutPid(self, request: Request, body: DataToStoreDTO, instance: InstanceNameWeigherDTO = Depends(get_query_params_name_node), tare: Optional[int] = None):
		status_modope, command_executed, error_message = 500, False, ""
		realtime = md_weigher.module_weigher.getRealtime(instance_name=instance.instance_name, weigher_name=instance.weigher_name)
		status = realtime.status
		current_tare = None
		if realtime.tare:
			current_tare = float(realtime.tare.replace("PT", "").replace(" ",  "")) if "." in realtime.tare or "," in realtime.tare else int(realtime.tare.replace("PT", "").replace(" ",  ""))
		gross_weight = None
		if realtime.gross_weight:
			gross_weight = float(realtime.gross_weight) if "." in realtime.gross_weight or "," in realtime.gross_weight else int(realtime.gross_weight)
		net_weight = None
		if realtime.net_weight:
			net_weight = float(realtime.net_weight) if "." in realtime.net_weight or "," in realtime.net_weight else int(realtime.net_weight)
		instance_weigher = md_weigher.module_weigher.getInstanceWeigher(instance_name=instance.instance_name, weigher_name=instance.weigher_name)
		firmware = instance_weigher[instance.instance_name]["terminal_data"]["firmware"]
		model_name = instance_weigher[instance.instance_name]["terminal_data"]["model_name"]
		serial_number = instance_weigher[instance.instance_name]["terminal_data"]["serial_number"]
		max_weight = instance_weigher[instance.instance_name]["max_weight"]
		min_weight = instance_weigher[instance.instance_name]["min_weight"]
		division = instance_weigher[instance.instance_name]["division"]
		take_of_weight_on_startup = instance_weigher[instance.instance_name]["take_of_weight_on_startup"]
		take_of_weight_before_weighing = instance_weigher[instance.instance_name]["take_of_weight_before_weighing"]
		if status != "ST":
			error_message = "Il peso non è stabile"
		elif int(realtime.gross_weight) < min_weight:
			error_message = f"Il peso è inferiore a {min_weight} kg"
		elif int(realtime.gross_weight) > max_weight:
			error_message = f"Il peso è maggiore di {max_weight} kg"
		elif tare and str(current_tare).isdigit() and current_tare > 0:
			error_message = "Non puoi passare la tara perchè è già impostata sulla pesa"
		elif tare > int(realtime.gross_weight):
			error_message = "Non puoi assegnare un tara più grande del peso lordo"
		if error_message:
			raise HTTPException(status_code=400, detail=error_message)
		access = await self.addAccess(request=None, body=AddAccessDTO(**{
			**body.dict(), 
			"number_in_out": 1,
			"type": TypeAccess.MANUALLY.name,
		}), status=AccessStatus.CLOSED.name)
		weighing_stored_db = add_data("weighing", {
			"date": dt.datetime.now(),
			"weigher": instance.weigher_name,
			"weigher_serial_number": serial_number,
			"pid": None,
			"tare": tare or current_tare,
			"is_preset_tare": True,
			"weight": gross_weight,
			"log": None,
			"idUser": request.state.user.id,
			"idOperator": None,
		})
		in_out = add_data("in_out", {
			"idAccess": access.id,
			"idMaterial": None,
			"idWeight1": None,
			"idWeight2": weighing_stored_db["id"],
			"net_weight": net_weight - tare if tare else net_weight,
			"idSubject": weighers_data[instance.instance_name][instance.weigher_name]["data"]["data_in_execution"]["subject"]["id"],
			"idVector": weighers_data[instance.instance_name][instance.weigher_name]["data"]["data_in_execution"]["vector"]["id"],
			"idDriver": weighers_data[instance.instance_name][instance.weigher_name]["data"]["data_in_execution"]["driver"]["id"],
			"typeSubject": TypeSubjectEnum[weighers_data[instance.instance_name][instance.weigher_name]["data"]["data_in_execution"]["typeSubject"]] if weighers_data[instance.instance_name][instance.weigher_name]["data"]["data_in_execution"]["typeSubject"] else None,
			"note": weighers_data[instance.instance_name][instance.weigher_name]["data"]["data_in_execution"].get("note"),
			"document_reference": weighers_data[instance.instance_name][instance.weigher_name]["data"]["data_in_execution"].get("document_reference"),
		})
		await self.setAccess(request=None, id=access.id, body=SetAccessDTO(**{"material": body.material.dict(), "operator2": body.operator.dict()}), idInOut=in_out["id"])
		last_in_out = get_in_out_by_id(in_out["id"])
		# AVVISA I CLIENT (ES. VISTA 3D) DI FARE IL FLASH SULLE FOTOCAMERE ATTIVE.
		# In questa pesata non vengono scattate né salvate foto: è solo un effetto visivo.
		cams = lb_config.g_config["app_api"]["weighers"][instance.instance_name]["nodes"][instance.weigher_name]["events"]["weighing"].get("cams", [])
		active_cams = [i for i, cam in enumerate(cams) if cam.get("active")]
		if active_cams:
			await self.broadcastRealtimeAsync(instance.instance_name, instance.weigher_name, {
				"weighing_flash": {"cam_indexes": active_cams}
			})
		# RECUPERA TUTTI I DATI UTILI ALLA STAMPA DEL REPORT
		node_config = lb_config.g_config["app_api"]["weighers"][instance.instance_name]["nodes"][instance.weigher_name]
		weighing_config = node_config["events"]["weighing"]
		fallback_printer = node_config["printer_name"]
		fallback_prints = node_config["number_of_prints"]
		reports_dir = utils.base_path_applications / lb_config.g_config["app_api"]["path_content"]  / "report"
		if tare > 0:
			event_type = "tare"
		elif last_in_out.idWeight2:
			event_type = "out"
		else:
			event_type = "in"
		generate_report = weighing_config["report"].get(event_type, False)
		printer_name = weighing_config.get("printer", {}).get(event_type) or fallback_printer
		number_of_prints = weighing_config.get("prints", {}).get(event_type) or fallback_prints
		path_pdf = lb_config.g_config["app_api"]["path_pdf"]
		name_file, variables, report = get_data_variables(last_in_out)
		# MANDA IN STAMPA I DATI RELATIVI ALLA PESATA
		if report:
			html = generate_html_report(reports_dir, report, v=variables.dict())
			pdf = printer.generate_pdf_from_html(html_content=html)
			if generate_report:
				job_id, message1, message2 = printer.print_pdf(pdf_bytes=pdf, printer_name=printer_name, number_of_prints=number_of_prints)
				# AVVISA I CLIENT (ES. VISTA 3D) DEL REPORT GENERATO E INVIATO ALLA STAMPANTE
				await self.broadcastRealtimeAsync(instance.instance_name, instance.weigher_name, {
					"weighing_report": {
						"printer_name": printer_name,
						"event_type": event_type,
						"in_out_id": last_in_out.id,
						"name_file": name_file,
						"printed": bool(job_id),
					}
				})
			# SALVA COPIA PDF
			if path_pdf and pdf:
				save_file_dir(path_pdf, name_file, pdf)
		return {
			"instance": instance,
			"in_out": in_out
		}

	async def Generic(self, request: Request, instance: InstanceNameWeigherDTO = Depends(get_query_params_name_node), weight: Optional[int] = None):
		status_modope, command_executed, error_message = 500, False, ""
		access_id = None
		in_out_id = None
		pesa_real_time = md_weigher.module_weigher.getRealtime(instance_name=instance.instance_name, weigher_name=instance.weigher_name)
		tare = pesa_real_time.tare
		photocells = pesa_real_time.photocells
		if weighers_data[instance.instance_name][instance.weigher_name]["data"]["id_selected"]["id"]:
			error_message = "Deselezionare l'id per effettuare la pesata di prova."
		elif weight is not None:
			# PESO FINTO: accetta un peso finto e non esegue il PID
				tare = 0
				is_preset_tare = False
				gross_weight = weight
				net_weight = None
				# CREA L'ACCESSO DI TIPO TEST
				access = await self.addAccess(request=None, body=AddAccessDTO(**{
					"vehicle": weighers_data[instance.instance_name][instance.weigher_name]["data"]["data_in_execution"]["vehicle"],
					"number_in_out": 1,
					"type": "TEST",
					"hidden": True
				}))
				access_id = access.id
				# RECUPERA IL MATERIALE DAI DATI IN ESECUZIONE
				id_material = weighers_data[instance.instance_name][instance.weigher_name]["data"]["data_in_execution"]["material"]["id"]
				description_material = weighers_data[instance.instance_name][instance.weigher_name]["data"]["data_in_execution"]["material"]["description"]
				# SALVA LA PESATA SENZA PID
				weighing_stored_db = add_data("weighing", {
					"date": dt.datetime.now(),
					"weigher": instance.weigher_name,
					"weigher_serial_number": None,
					"pid": None,
					"tare": tare,
					"is_preset_tare": is_preset_tare,
					"weight": gross_weight,
					"log": None,
					"idUser": request.state.user.id,
					"idOperator": None,
				})
				# CREA IL RECORD IN-OUT: primo peso se tara=0, secondo peso se tara>0
				in_out = add_data("in_out", {
					"idAccess": access.id,
					"idMaterial": id_material,
					"idWeight1": weighing_stored_db["id"] if tare == 0 else None,
					"idWeight2": weighing_stored_db["id"] if tare > 0 else None,
					"net_weight": net_weight if tare > 0 else None,
					"idSubject": weighers_data[instance.instance_name][instance.weigher_name]["data"]["data_in_execution"]["subject"]["id"],
					"idVector": weighers_data[instance.instance_name][instance.weigher_name]["data"]["data_in_execution"]["vector"]["id"],
					"idDriver": weighers_data[instance.instance_name][instance.weigher_name]["data"]["data_in_execution"]["driver"]["id"],
					"typeSubject": TypeSubjectEnum[weighers_data[instance.instance_name][instance.weigher_name]["data"]["data_in_execution"]["typeSubject"]] if weighers_data[instance.instance_name][instance.weigher_name]["data"]["data_in_execution"]["typeSubject"] else None,
					"note": weighers_data[instance.instance_name][instance.weigher_name]["data"]["data_in_execution"].get("note"),
					"document_reference": weighers_data[instance.instance_name][instance.weigher_name]["data"]["data_in_execution"].get("document_reference"),
				})
				in_out_id = in_out["id"]
				# CHIUDI L'ACCESSO
				update_data("access", access.id, {
					"status": AccessStatus.CLOSED,
					"hidden": False
				})
				# RECUPERA L'IN-OUT CON TUTTE LE RELAZIONI PER LA STAMPA
				last_in_out = get_in_out_by_id(in_out["id"])
				# RIMUOVE I DATI IN ESECUZIONE E L'ID SELEZIONATO
				self.deleteData(instance_name=instance.instance_name, weigher_name=instance.weigher_name)
				# STAMPA DEL REPORT
				node_config = lb_config.g_config["app_api"]["weighers"][instance.instance_name]["nodes"][instance.weigher_name]
				weighing_config = node_config["events"]["weighing"]
				fallback_printer = node_config["printer_name"]
				fallback_prints = node_config["number_of_prints"]
				reports_dir = utils.base_path_applications / lb_config.g_config["app_api"]["path_content"] / "report"
				generate_report = weighing_config["report"].get("generic", True)
				printer_name = weighing_config.get("printer", {}).get("generic") or fallback_printer
				number_of_prints = weighing_config.get("prints", {}).get("generic") or fallback_prints
				path_pdf = lb_config.g_config['app_api']['path_pdf']
				if not path_pdf.startswith("/"):
					path_pdf = f"{base_path}/{path_pdf}"
				name_file, variables, report = get_data_variables(last_in_out, is_generic=True)
				# MANDA IN STAMPA I DATI RELATIVI ALLA PESATA
				if generate_report and report:
					html = generate_html_report(reports_dir, report, v=variables.dict())
					pdf = printer.generate_pdf_from_html(html_content=html)
					if pdf:
						job_id, message1, message2 = printer.print_pdf(pdf_bytes=pdf, printer_name=printer_name, number_of_prints=number_of_prints)
						# AVVISA I CLIENT (ES. VISTA 3D) DEL REPORT GENERATO E INVIATO ALLA STAMPANTE
						await self.broadcastRealtimeAsync(instance.instance_name, instance.weigher_name, {
							"weighing_report": {
								"printer_name": printer_name,
								"event_type": "generic",
								"in_out_id": last_in_out.id,
								"name_file": name_file,
								"printed": bool(job_id),
							}
						})
						# SALVA COPIA PDF
						if path_pdf:
							save_file_dir(path_pdf, name_file, pdf)
				# GENERA CSV
				generate_csv = weighing_config.get("csv", {}).get("generic", False)
				path_csv = lb_config.g_config['app_api']['path_csv']
				if not path_csv.startswith("/"):
					path_csv = f"{base_path}/{path_csv}"
				if generate_csv and path_csv:
					csv = generate_csv_report(variables)
					if csv:
						save_file_dir(path_csv, name_file.replace(".pdf", ".csv"), csv)
				status_modope = 200
				command_executed = True
		elif tare != "0":
			error_message = "Eliminare la tara per effettuare la pesata generica."
		elif photocells == True:
			error_message = "Il mezzo non è correttamente posizionato sulla pesa."
		else:
			# MODALITA' NORMALE: esegue il PID sulla pesa fisica
			access = await self.addAccess(request=None, body=AddAccessDTO(**{
				"vehicle": weighers_data[instance.instance_name][instance.weigher_name]["data"]["data_in_execution"]["vehicle"],
				"number_in_out": 1,
				"type": "TEST",
				"hidden": True
			}))
			data_assigned = DataAssignedDTO(**{"accessId": access.id, "userId": request.state.user.id})
			status_modope, command_executed, error_message = md_weigher.module_weigher.setModope(
				instance_name=instance.instance_name,
				weigher_name=instance.weigher_name,
				modope="WEIGHING",
			  	data_assigned=data_assigned
			)
			access_id = access.id
			if error_message:
				await self.deleteAccess(request=None, id=access.id)
		return {
			"instance": instance,
			"command_details": {
				"status_modope": status_modope,
				"command_executed": command_executed,
				"error_message": error_message
			},
			"access_id": access_id,
			"in_out_id": in_out_id
		}

	async def Weight1(self, request: Request, instance: InstanceNameWeigherDTO = Depends(get_query_params_name_node)):
		status_modope, command_executed, error_message = 500, False, ""
		pesa_real_time = md_weigher.module_weigher.getRealtime(instance_name=instance.instance_name, weigher_name=instance.weigher_name)
		tare = pesa_real_time.tare
		photocells = pesa_real_time.photocells
		weigher = md_weigher.module_weigher.getInstanceWeigher(instance_name=instance.instance_name, weigher_name=instance.weigher_name)[instance.instance_name]
		take_of_weight_on_startup = weigher["take_of_weight_on_startup"]
		take_of_weight_before_weighing = weigher["take_of_weight_before_weighing"]
		current_id = weighers_data[instance.instance_name][instance.weigher_name]["data"]["id_selected"]["id"]
		access = None
		status_modope = None
		command_executed = None
		error_message = None
		if take_of_weight_on_startup is True:
			error_message = "Scaricare la pesa dopo l'avvio del programma"
		# if take_of_weight_before_weighing is True:
		# 	error_message = "Scaricare la pesa prima di eseguire nuova pesata"
		if current_id:
			access = get_access_by_id(current_id)
		if access and len(access.in_out) > 0 and weighers_data[instance.instance_name][instance.weigher_name]["data"]["id_selected"]["weight1"] is not None:
			error_message = "Il mezzo ha già effettuato l'entrata."
		elif access and access.mode == AccessMode.TRANSIT:
			error_message = "L'accesso è abilitato per il solo transito sulla pesa."
		elif not access:
			access = await self.addAccess(request=None, body=AddAccessDTO(**{
					"vehicle": weighers_data[instance.instance_name][instance.weigher_name]["data"]["data_in_execution"]["vehicle"], 
				 	"number_in_out": 1,
				  	"type": "MANUALLY",
				   	"hidden": True
				}))
			current_id = access.id
		if tare != "0":
			error_message = "Eliminare la tara per effettuare l'entrata del mezzo."
		if photocells == True:
			error_message = "Il mezzo non è correttamente posizionato sulla pesa."
		if not error_message:
			data_assigned = DataAssignedDTO(**{"accessId": current_id, "userId": request.state.user.id})
			status_modope, command_executed, error_message = md_weigher.module_weigher.setModope(
				instance_name=instance.instance_name, 
				weigher_name=instance.weigher_name, 
				modope="WEIGHING", 
				data_assigned=data_assigned,
				skip_take_of_weight_check=True
			)
		if error_message and access.hidden is True:
			await self.deleteAccess(request=None, id=current_id)
		return {
			"instance": instance,
			"command_details": {
				"status_modope": status_modope,
				"command_executed": command_executed,
				"error_message": error_message
			},
			"access_id": current_id
		}

	async def Weight2(self, request: Request, instance: InstanceNameWeigherDTO = Depends(get_query_params_name_node)):
		status_modope, command_executed, error_message = 500, False, ""
		pesa_real_time = md_weigher.module_weigher.getRealtime(instance_name=instance.instance_name, weigher_name=instance.weigher_name)
		net_weight = pesa_real_time.net_weight
		tare = pesa_real_time.tare
		photocells = pesa_real_time.photocells
		weigher = md_weigher.module_weigher.getInstanceWeigher(instance_name=instance.instance_name, weigher_name=instance.weigher_name)[instance.instance_name]
		take_of_weight_on_startup = weigher["take_of_weight_on_startup"]
		take_of_weight_before_weighing = weigher["take_of_weight_before_weighing"]
		idAccess = weighers_data[instance.instance_name][instance.weigher_name]["data"]["id_selected"]["id"]
		access = None
		if take_of_weight_on_startup is True:
			error_message = "Scaricare la pesa dopo l'avvio del programma"
		# elif take_of_weight_before_weighing is True:
		# 	error_message = "Scaricare la pesa prima di eseguire nuova pesata"
		elif net_weight != "" and float(net_weight) < 0 and lb_config.g_config["app_api"]["use_preset_weight"] is False:
			error_message = "Il peso netto non può essere negativo."
		elif photocells == True:
			error_message = "Il mezzo non è correttamente posizionato sulla pesa."
		else:
			if idAccess:
				access = get_access_by_id(idAccess)
			just_created = False
			if access:
				if access.mode == AccessMode.TRANSIT:
					error_message = "L'accesso è abilitato per il solo transito sulla pesa."
				if len(access.in_out) == 0 and tare == "0":
					error_message = "Inserire una tara o effettuare una entrata prima di effettuare l'uscita del mezzo tramite id."
				if len(access.in_out) > 0 and weighers_data[instance.instance_name][instance.weigher_name]["data"]["id_selected"]["weight1"] is None and tare == "0":
					error_message = "E' necessario effettuare l'entrata del mezzo"
				if access.mode == AccessMode.GENERIC:
					error_message = "La prenotazione è generica: effettuare la pesata di entrata."
			if not access:
				if tare == "0":
					error_message = "Nessun id impostato per effettuare l'uscita."
				else:
					access = await self.addAccess(request=None, body=AddAccessDTO(**{
						"vehicle": weighers_data[instance.instance_name][instance.weigher_name]["data"]["data_in_execution"]["vehicle"], 
						"number_in_out": 1,
					  	"type": "MANUALLY",
						"hidden": True
					}))
					idAccess = access.id
					just_created = True
			if idAccess and not error_message:
				data_assigned = DataAssignedDTO(**{"accessId": idAccess, "userId": request.state.user.id})
				status_modope, command_executed, error_message = md_weigher.module_weigher.setModope(
					instance_name=instance.instance_name, 
					weigher_name=instance.weigher_name, 
					modope="WEIGHING", 
					data_assigned=data_assigned,
					skip_take_of_weight_check=True)
			if error_message and just_created:
				await self.deleteAccess(request=None, id=idAccess)
		return {
			"instance": instance,
			"command_details": {
				"status_modope": status_modope,
				"command_executed": command_executed,
				"error_message": error_message
			},
			"access_id": idAccess
		}

	async def Tare(self, instance: InstanceNameWeigherDTO = Depends(get_query_params_name_node)):
		status_modope, command_executed, error_message = 500, False, ""
		data_id_selected = weighers_data[instance.instance_name][instance.weigher_name]["data"]["id_selected"]
		execution = True
		if data_id_selected["id"] and data_id_selected["weight1"]:
			error_message = "Non puoi effettuare la preset tara perchè il mezzo ha già effettuato una entrata."
			execution = False
		if execution:
			status_modope, command_executed, error_message = md_weigher.module_weigher.setModope(instance_name=instance.instance_name, weigher_name=instance.weigher_name, modope="TARE")
		return {
			"instance": instance,
			"command_details": {
				"status_modope": status_modope,
				"command_executed": command_executed,
				"error_message": error_message
			}
		}

	async def PresetTare(self, instance: InstanceNameWeigherDTO = Depends(get_query_params_name_node), tare: Optional[int] = 0):
		status_modope, command_executed, error_message = 500, False, ""
		data_id_selected = weighers_data[instance.instance_name][instance.weigher_name]["data"]["id_selected"]
		execution = True
		if data_id_selected["id"] and data_id_selected["weight1"]:
			error_message = "Non puoi effettuare la preset tara perchè il mezzo ha già effettuato una entrata."
			execution = False
		if execution:
			status_modope, command_executed, error_message = md_weigher.module_weigher.setModope(instance_name=instance.instance_name, weigher_name=instance.weigher_name, modope="PRESETTARE", presettare=tare)
		return {
			"instance": instance,
			"command_details": {
				"status_modope": status_modope,
				"command_executed": command_executed,
				"error_message": error_message
			}
		}

	async def Zero(self, instance: InstanceNameWeigherDTO = Depends(get_query_params_name_node)):
		status_modope, command_executed, error_message = md_weigher.module_weigher.setModope(instance_name=instance.instance_name, weigher_name=instance.weigher_name, modope="ZERO")
		return {
			"instance": instance,
			"command_details": {
				"status_modope": status_modope,
				"command_executed": command_executed,
				"error_message": error_message
			}
		}

	async def Rele(self, instance: InstanceNameWeigherDTO = Depends(get_query_params_name_node), rele: Optional[str] = None):
		if not rele:
			raise HTTPException(status_code=400, detail="Need to insert a rele")
		reles = lb_config.g_config["app_api"]["weighers"][instance.instance_name]["nodes"][instance.weigher_name]["rele"].copy()
		if rele not in reles:
			raise HTTPException(status_code=400, detail="Rele doesn't exist in configuration")
		rele = (rele, lb_config.g_config["app_api"]["weighers"][instance.instance_name]["nodes"][instance.weigher_name]["rele"][rele])
		modope = "OPENRELE" if rele[1] == 0 else "CLOSERELE"
		status_modope, command_executed, error_message = md_weigher.module_weigher.setModope(instance_name=instance.instance_name, weigher_name=instance.weigher_name, modope=modope, port_rele=rele)
		return {
			"instance": instance,
			"command_details": {
				"status_modope": status_modope,
				"command_executed": command_executed,
				"error_message": error_message
			}
		}
  
	async def websocket_endpoint_realtime(self, websocket: WebSocket, instance: InstanceNameWeigherDTO = Depends(get_query_params_name_node)):
		await weighers_data[instance.instance_name][instance.weigher_name]["sockets"].manager_realtime.connect(websocket)

		# Task per gestire i ping dal client
		async def handle_ping():
			try:
				while True:
					data = await websocket.receive_json()
					if data.get("type") == "ping":
						await websocket.send_json({"type": "pong"})
			except:
				weighers_data[instance.instance_name][instance.weigher_name]["sockets"].manager_realtime.disconnect(websocket)

		ping_task = asyncio.create_task(handle_ping())

		while instance.instance_name in weighers_data and instance.weigher_name in weighers_data[instance.instance_name]:
			weigher = md_weigher.module_weigher.getInstanceWeigher(instance_name=instance.instance_name, weigher_name=instance.weigher_name)[instance.instance_name]
			status = weigher["status"]
			always_execute_realtime_in_undeground = weigher["always_execute_realtime_in_undeground"]
			modope_on_close = "REALTIME" if always_execute_realtime_in_undeground else "OK"
			if websocket not in weighers_data[instance.instance_name][instance.weigher_name]["sockets"].manager_realtime.active_connections:
				if len(weighers_data[instance.instance_name][instance.weigher_name]["sockets"].manager_realtime.active_connections) == 0:
					# Grace period: aspetta 1.5 secondi per dare tempo a un nuovo client di connettersi (es. durante refresh pagina)
					await asyncio.sleep(1.5)
					# Ricontrolla se nel frattempo si è connesso un nuovo client
					if len(weighers_data[instance.instance_name][instance.weigher_name]["sockets"].manager_realtime.active_connections) == 0:
						data = await self.GetData(instance=instance)
						if data["id_selected"]["need_to_confirm"] is False:
							await self.DeleteData(instance=instance)
						await self.StopAllCommand(instance=instance)
						md_weigher.module_weigher.setModope(instance_name=instance.instance_name, weigher_name=instance.weigher_name, modope=modope_on_close)
				break
			if len(weighers_data[instance.instance_name][instance.weigher_name]["sockets"].manager_realtime.active_connections) > 0:
				connecting = md_weigher.module_weigher.getInstanceConnecting(instance_name=instance.instance_name)
				if connecting:
					await weighers_data[instance.instance_name][instance.weigher_name]["sockets"].manager_realtime.broadcast({
						"status": "Connessione in corso...",
						"type":"--",
						"net_weight": "--",
						"gross_weight":"--",
						"tare":"--",
						"unite_measure": "--",
						"potential_net_weight": None
					})
				elif status == 200:
					modope_in_execution = md_weigher.module_weigher.getModope(instance_name=instance.instance_name, weigher_name=instance.weigher_name)
					if modope_in_execution in ["OK", "DIAGNOSTIC"]:
						if modope_in_execution == "DIAGNOSTIC":
							await weighers_data[instance.instance_name][instance.weigher_name]["sockets"].manager_realtime.broadcast({
								"status":"Diagnostica in corso",
								"type":"--",
								"net_weight": "--",
								"gross_weight":"--",
								"tare":"--",
								"unite_measure": "--",
								"potential_net_weight": None
							})
						md_weigher.module_weigher.setModope(instance_name=instance.instance_name, weigher_name=instance.weigher_name, modope="REALTIME")
				else:
					message = "Errore di connessione"
					if status in [305, 201]:
						message = "Errore di ricezione"
					await weighers_data[instance.instance_name][instance.weigher_name]["sockets"].manager_realtime.broadcast({
						"status": message,
						"type":"--",
						"net_weight": "--",
						"gross_weight":"--",
						"tare":"--",
						"unite_measure": "--",
						"potential_net_weight": None
					})
			else:
				data = await self.GetData(instance=instance)
				if data["id_selected"]["need_to_confirm"] is False:
					await self.DeleteData(instance=instance)
				await self.StopAllCommand(instance=instance)
				md_weigher.module_weigher.setModope(instance_name=instance.instance_name, weigher_name=instance.weigher_name, modope=modope_on_close)
				break
			await asyncio.sleep(0.1)

		ping_task.cancel()

	async def websocket_endpoint_diagnostic(self, websocket: WebSocket, instance: InstanceNameWeigherDTO = Depends(get_query_params_name_node)):
		await weighers_data[instance.instance_name][instance.weigher_name]["sockets"].manager_diagnostic.connect(websocket)

		async def handle_disconnect():
			try:
				while True:
					await websocket.receive_text()
			except:
				weighers_data[instance.instance_name][instance.weigher_name]["sockets"].manager_diagnostic.disconnect(websocket)

		disconnect_task = asyncio.create_task(handle_disconnect())

		while instance.instance_name in weighers_data and instance.weigher_name in weighers_data[instance.instance_name]:
			weigher = md_weigher.module_weigher.getInstanceWeigher(instance_name=instance.instance_name, weigher_name=instance.weigher_name)[instance.instance_name]
			status = weigher["status"]
			diagnostic_has_priority_than_realtime = weigher["diagnostic_has_priority_than_realtime"]
			always_execute_realtime_in_undeground = weigher["always_execute_realtime_in_undeground"]
			modope_on_close = "REALTIME" if always_execute_realtime_in_undeground else "OK"
			if websocket not in weighers_data[instance.instance_name][instance.weigher_name]["sockets"].manager_diagnostic.active_connections:
				if len(weighers_data[instance.instance_name][instance.weigher_name]["sockets"].manager_diagnostic.active_connections) == 0:
					# Grace period: aspetta 1.5 secondi per dare tempo a un nuovo client di connettersi (es. durante refresh pagina)
					await asyncio.sleep(1.5)
					# Ricontrolla se nel frattempo si è connesso un nuovo client
					if len(weighers_data[instance.instance_name][instance.weigher_name]["sockets"].manager_diagnostic.active_connections) == 0:
						await self.StopAllCommand(instance=instance)
						md_weigher.module_weigher.setModope(instance_name=instance.instance_name, weigher_name=instance.weigher_name, modope=modope_on_close)
				break
			if len(weighers_data[instance.instance_name][instance.weigher_name]["sockets"].manager_diagnostic.active_connections) > 0:
				if status == 200:
					modope_in_execution = md_weigher.module_weigher.getModope(instance_name=instance.instance_name, weigher_name=instance.weigher_name)
					if modope_in_execution in ["OK", "REALTIME"]:
						if modope_in_execution == "REALTIME" and not diagnostic_has_priority_than_realtime:
							await weighers_data[instance.instance_name][instance.weigher_name]["sockets"].manager_diagnostic.broadcast({
								"status": "Realtime in esecuzione"
							})
						md_weigher.module_weigher.setModope(instance_name=instance.instance_name, weigher_name=instance.weigher_name, modope="DIAGNOSTIC")
				else:
					message = "Pesa scollegata"
					if status == 301:
						message = "Connessione non settata"
					elif status == 201:
						message = "Protocollo pesa non valido"
					await weighers_data[instance.instance_name][instance.weigher_name]["sockets"].manager_diagnostic.broadcast({
						"status": message
					})
			else:
				await self.StopAllCommand(instance=instance)
				md_weigher.module_weigher.setModope(instance_name=instance.instance_name, weigher_name=instance.weigher_name, modope=modope_on_close)
				break
			await asyncio.sleep(1)

		disconnect_task.cancel()

	async def websocket_endpoint_log(self, websocket: WebSocket, instance: InstanceNameWeigherDTO = Depends(get_query_params_name_node)):
		await weighers_data[instance.instance_name][instance.weigher_name]["sockets"].manager_log.connect(websocket)

		async def handle_disconnect():
			try:
				while True:
					await websocket.receive_text()
			except:
				weighers_data[instance.instance_name][instance.weigher_name]["sockets"].manager_log.disconnect(websocket)

		disconnect_task = asyncio.create_task(handle_disconnect())

		while instance.instance_name in weighers_data and instance.weigher_name in weighers_data[instance.instance_name]:
			weigher = md_weigher.module_weigher.getInstanceWeigher(instance_name=instance.instance_name, weigher_name=instance.weigher_name)[instance.instance_name]
			status = weigher["status"]
			if websocket not in weighers_data[instance.instance_name][instance.weigher_name]["sockets"].manager_log.active_connections:
				break
			connecting = md_weigher.module_weigher.getInstanceConnecting(instance_name=instance.instance_name)
			if connecting:
				await weighers_data[instance.instance_name][instance.weigher_name]["sockets"].manager_log.broadcast({
					"status": "Connessione in corso..."
				})
			elif status != 200:
				message = "Errore di connessione"
				if status in [305, 201]:
					message = "Errore di ricezione"
				elif status == 301:
					message = "Connessione non settata"
				await weighers_data[instance.instance_name][instance.weigher_name]["sockets"].manager_log.broadcast({
					"status": message
				})
			else:
				await weighers_data[instance.instance_name][instance.weigher_name]["sockets"].manager_log.broadcast({
					"status": "ok"
				})
			await asyncio.sleep(1)

		disconnect_task.cancel()