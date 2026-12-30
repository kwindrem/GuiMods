#!/usr/bin/env python
#!/usr/bin/env python

# This program integrates an external transfer switch ahead of the single AC input
# of a MultiPlus or Quattro inverter/charger.
#
# A new type of digital input is defined to provide select grid or generator input profiles
#
# When the external transfer switch changes between grid and generator the data for that input must be switched between
#  grid and generator settings
#
# These two sets of settings are stored in dbus Settings.
# When the transfer switch digital input changes, this program switches
#   the Multiplus settings between these two stored values
# When the user changes the settings, the grid or generator-specific Settings are updated
#
# In order to function, one of the digital inputs MAY be set to External AC Transfer Switch
#	to provide the most accurate control over current limits, etc
# This input should be connected to a contact closure on the external transfer switch to indicate
#	which of it's sources is switched to its output
# Many systems do not provide that output from the transfer switch
#	in this case, the "generator is running" state may be used in stead
# WARNING: when "is running" is used to control the transfer switch logic, 
#	the input current will be set to the generator value any time the generator is running
#	even if the grid is still routed to AC input
#
# new values are read at time of processing, then at the end a self. version of the value is updated
#	until that update, the self. version represents the old value (from the last scan)
#	comparing them detects changes
#	also the old value is often useful to restore a change when leaving a condition
#
# For Quattro, the /Settings/TransferSwitch/TransferSwitchOnAc2 tells this program where the transfer switch is connected:
#	0 if connected to AC 1 In
#	1 if connected to AC 2 In

# note: previous versions saved and restored StopWhenAc1Available StopWhenAc2Available
#	however these are now handled in startstop so that code was removed from here


import platform
import argparse
import logging
import sys
import subprocess
import os
import time
import dbus
from gi.repository import GLib
# add the path to our own packages for import
sys.path.insert(1, "/data/SetupHelper/velib_python")
from vedbus import VeDbusService
from ve_utils import wrap_dbus_value
from settingsdevice import SettingsDevice
from dbusmonitor import DbusMonitor
from dbus.mainloop.glib import DBusGMainLoop

dbusSettingsService = "com.victronenergy.settings"
dbusSystemService = "com.victronenergy.system"
dbusGensetBase = "com.victronenergy.generator"
dbusDigInputBase = "com.victronenergy.digitalinput"

generatorCurrentLimitPath = '/Settings/TransferSwitch/GeneratorCurrentLimit'
gridTypePath = '/Settings/TransferSwitch/GridType'
tsOnAc2Path = '/Settings/TransferSwitch/TransferSwitchOnAc2'
tsModePath = '/Settings/TransferSwitch/Mode'

acIn1TypePath = '/Settings/SystemSetup/AcInput1'
acIn2TypePath = '/Settings/SystemSetup/AcInput2'

generatorIsRunningPath = '/IsRunning'

activeInputPath = '/Ac/ActiveIn/ActiveInput'
currentLimitIsAdjustablePath = '/Ac/ActiveIn/CurrentLimitIsAdjustable'
vebusCurrentLimitPath = '/Ac/ActiveIn/CurrentLimit'
numberOfInputsPath = '/Ac/NumberOfAcInputs'

digInStatePath = '/State'
digInTypePath = '/Type'


# dbus monitor utilities


# extracts root service name, removing specific instance 
def	getServiceClass (service):
	return '.'.join(service.split('.', 3)[:3])

# builds tree of dbus parameters to monitor
def	buildDbusTree (handlers):
	tree = {}
	for service_class, path in handlers:
		tree.setdefault(service_class, {})[path] = DEFAULT_OPT
	return tree


# setup the monitor with a common callback for all messages
# 	list of parameters is build from handlers dictionary
#	dispatches to specific handler functions from handler dictionary
#
#	returns the reference to the dbus monitor

def createMonitor (owner, handlers):
	def on_value_changed (service, path, options, changes, device_instance):
		print ("#### value changed", service, path, changes.get('Value'), device_instance, flush=True)
		handler = handlers.get( (getServiceClass(service), path) )
		if handler is None:
			return
		handler(owner, service, device_instance, changes.get('Value'), device_instance)

	return DbusMonitor (buildDbusTree(handlers), valueChangedCallback=on_value_changed)


class ExternalTransferSwitch:

	DUMMY = {'code': None, 'whenToLog': 'configChange', 'accessLevel': None}
	DBUS_TREE =\
	{
		dbusSystemService:
		{
			'/VebusService': DUMMY,
		},
		'com.victronenergy.vebus':
		{
			currentLimitIsAdjustablePath: DUMMY,
			vebusCurrentLimitPath: DUMMY,
			numberOfInputsPath: DUMMY,
			activeInputPath: DUMMY,
		},
		dbusSettingsService:
		{
			acIn1TypePath: DUMMY,
			acIn2TypePath: DUMMY,
		},
		dbusGensetBase:
		{
			generatorIsRunningPath: DUMMY,
		},
		dbusDigInputBase:
		{
			digInTypePath: DUMMY,
			digInStatePath: DUMMY,
		},
	}


	# an async dbus set
	#	service is the full dbus service, not just the service class
	#	path is the full dbus path
	#	value is the new value for the specified service  and path
	#
	# errors are logged locally if localHandlers is True
	#	set localHandlers=False in call if you don't want internal logging
	# errorHandler and replyHandler are always called if included in the call

	def setDbusValue (self, service, path, value,
						timeout=0.5, replyHandler=None, errorHandler=None,
						localHandlers=True, logSuccess=False):

		def loacalReply (rc):
			returnCode = int (rc)	# convert int32 to int
			if returnCode == 0:
				if logSuccess:
					logging.info (f"setDbusValue '{service}' '{path}' '{value}' success")
			elif localHandlers:
				logging.error (f"setDbusValue '{service}' '{path}' '{value}' failed with {returnCode}")
			if replyHandler is not None:
				replyHandler(returnCode)

		def localError (err):
			if localHandlers:
				logging.error (f"setDbusValue '{service}' '{path}' '{value}' failed")
				logging.error (err)
			if errorHandler is not None:
				replyHandler(err)
		
		try:
			self.theBus.call_async (
									service, path,
									dbus_interface='com.victronenergy.BusItem',
									method='SetValue', signature=None,
									args=[wrap_dbus_value(value)],
									reply_handler = loacalReply,
									error_handler = localError,
									timeout=timeout,
									)
		except Exception as exc:
			localError (exc)


	def updateVebus (self):
		vebusService = self.dbusMonitor.get_value (dbusSystemService, '/VebusService')
		if vebusService in ( None, "" , "---" ):	# handle strange values as None
			vebusService = None
			# these will force updates when vebus comes back on-line
			#	and also insures stale values are not used while off-line
			numberOfAcInputs = None
			currentLimitIsAdjustable = False
			remoteGeneratorSelected = None
			activeAcInput = None
		else:
			numberOfAcInputs = self.dbusMonitor.get_value (vebusService, numberOfInputsPath)
			currentLimitIsAdjustable = bool ( self.dbusMonitor.get_value (vebusService, currentLimitIsAdjustablePath) )
			if currentLimitIsAdjustable != self.currentLimitIsAdjustable:
				self.currentLimitIsAdjustable = currentLimitIsAdjustable
				self.vebusAvailChanged = True
			activeAcInput = self.dbusMonitor.get_value (vebusService, activeInputPath)

		# log vebus change
		if vebusService != self.vebusService:
			self.vebusAvailChanged = True
			if vebusService is None:
				logging.info ("Multi/Quattro disappeared - /VebusService invalid")
			elif self.numberOfAcInputs == 2:
				logging.info (f"Quattro discovered at {vebusService}" )
			else:
				logging.info (f"Multi discovered at {vebusService}" )

		# get stored grid type and vaidate it
		#	use the local value below to avoid a set/get race
		#	especialy when using setDbusValue which does an async set
		gridType = self.DbusSettings['gridInputType']
		if gridType not in (1, 3):	# 'grid', 'shore'
			logging.warning ("Invalid saved grid type {gridType} - changing to 1 ('grid')")
			gridType = 1
			self.DbusSettings['gridInputType'] = gridType

		# check to see where the transfer switch is connected
		if numberOfAcInputs == 2 and self.DbusSettings['tsOnAc2'] == 1:
			tsOnAc2 = True
			acInputTypePath = acIn2TypePath
		else:
			tsOnAc2 = False
			acInputTypePath = acIn1TypePath

		if activeAcInput == 0 and not tsOnAc2:
			tsOnActiveInput = True
		elif activeAcInput == 1 and tsOnAc2:
			tsOnActiveInput = True
		else:
			tsOnActiveInput = False

		if tsOnAc2 != self.tsOnAc2:
			# if on generator restore ac input type if on generator BEFORE switching ts location to other AC input
			if self.onGenerator and self.acInputTypePath is not None:
				# this does not cause a race with getting acInputType below
				#	since acInputTypePath will be different then !!!!
				self.setDbusValue ( dbusSettingsService, self.acInputTypePath, gridType )

		acInputType = self.dbusMonitor.get_value (dbusSettingsService, self.acInputTypePath)
		if acInputType != self.acInputType:
			# input type changed while on grid - update local storage for grid input type
			if not self.onGenerator:
				if acInputType in (1,3):
					self.DbusSettings['gridInputType'] = acInputType
				else:
					logging.warning (f"Invaid ac input type {acInputType} - grid input set to 1 ('grid') as a valid default")

		self.vebusService = vebusService
		self.numberOfAcInputs = numberOfAcInputs
		self.activeAcInput = activeAcInput
		self.acInputTypePath = acInputTypePath
		self.tsOnAc2 = tsOnAc2
		self.acInputType = acInputType
		self.tsOnActiveInput = tsOnActiveInput

	# interconnect vebus Current Limit with the generator and grid specific storage
	#	allowing user to change one of the stored current limits without
	#	conflicting with a transfer switch toggle
	#
	# to avoid ts current limit changes conflicting with user input changes to any of the three current limits,
	#	the link between the three limits is disabled briefly at a to grid or to generator transition
	#
	# note: vebus, grid and generator current limits can be set in the UI
	#	but also changed in transferToGenerator () and transferToGrid ()
	#
	# ts current limit interconnection is handled in transferToGenerator () and transferToGrid ()
	#
	# read dbus values
	# then do all comparisons and changes on local varaiabl
	# then update dbus and self.xxx values if they changed

	def	updateCurrentLimits (self):
		if not self.tsActive or self.vebusService is None:
			return
		# skip updates to allow ts changes to settle
		if self.loopStartTime < self.lastTsChange + 2:
			return

		vebusChanged = False
		gridChanged = False
		generatorChanged = False
		if self.vebusService is not None:
			vebusCurrentLimit = self.dbusMonitor.get_value (self.vebusService, vebusCurrentLimitPath)
			if vebusCurrentLimit != self.vebusCurrentLimit:
				self.vebusCurrentLimit = vebusCurrentLimit
				if vebusCurrentLimit is not None:
					vebusChanged = True
		gridCurrentLimit = self.DbusSettings['gridCurrentLimit']
		if gridCurrentLimit != self.gridCurrentLimit:
			self.gridCurrentLimit = gridCurrentLimit
			if gridCurrentLimit is not None:
				gridChanged = True
		generatorCurrentLimit = self.DbusSettings['generatorCurrentLimit']
		if generatorCurrentLimit != self.generatorCurrentLimit:
			self.generatorCurrentLimit = generatorCurrentLimit
			if generatorCurrentLimit is not None:
				generatorChanged = True

		if vebusChanged:
			if self.onGenerator:
				generatorCurrentLimit = vebusCurrentLimit
			else:
				gridCurrentLimit = vebusCurrentLimit
		elif gridChanged:
			if not self.onGenerator:
				vebusCurrentLimit = gridCurrentLimit
		elif generatorChanged:
			if self.onGenerator:
				vebusCurrentLimit = generatorCurrentLimit

		if vebusCurrentLimit != self.vebusCurrentLimit:
			self.vebusCurrentLimit = vebusCurrentLimit
			if self.vebusService is not None:
				self.setDbusValue (self.vebusService, vebusCurrentLimitPath, vebusCurrentLimit)
		if gridCurrentLimit != self.gridCurrentLimit:
			self.gridCurrentLimit = gridCurrentLimit
			self.DbusSettings['gridCurrentLimit'] = gridCurrentLimit
		if generatorCurrentLimit != self.generatorCurrentLimit:
			self.generatorCurrentLimit = generatorCurrentLimit
			self.DbusSettings['generatorCurrentLimit'] = generatorCurrentLimit

	# scan all digital inputs for one of the correct type
	#	text value is used for type since the numeric values
	#	can change between firmware versions
	def updateDigitalInput (self):
		onGenerator = False
		serviceName = None
		for svc in self.dbusMonitor.servicesByClass.get(dbusDigInputBase, ()):
			paths = svc.paths
			typeItem = paths.get(digInTypePath)
			if typeItem is None or typeItem.text is None:
				continue
			if str (typeItem.text) != 'Transfer switch':
				continue
			stateItem = paths.get(digInStatePath)
			if stateItem is None or stateItem.value is None:
				continue
			# everything valid - found the correct input
			# state value pairs may shift so look at only the LSB
			onGenerator = not bool (stateItem.value & 1)
			serviceName = svc.name
			break
		if serviceName is not None:
			self.digitalInputOnGenerator = onGenerator
			if self.digitalInputService is None:
				self.digInAvailChanged = True
			if serviceName != self.digitalInputService:
				logging.info (f"External transfer switch digital input found: {serviceName}")
				self.digitalInputService = serviceName
		else:
			self.digitalInputOnGenerator = False
			if self.digitalInputService is not None:
				self.digInAvailChanged = True
			if self.digitalInputService is not None:
				logging.info ("External transfer switch digital input no longer valid")
				self.digitalInputService = None


	def updateGenset (self):
		isRunning = self.dbusMonitor.get_value (dbusGensetBase + ".startstop0", generatorIsRunningPath)
		isValid = isRunning is not None
		if isValid != self.generatorIsRunningValid:
			self.genAvailChanged = True
			if isValid:
				logging.info ("genset is responding")
				self.generatorIsRunningValid = True
			else:
				logging.info ("genset not responding")
				self.generatorIsRunningValid = False
		if isRunning == 1 and isValid:
			self.generatorIsRunning = True
		else:
			self.generatorIsRunning = False


	def transferToGrid (self):
		logging.info ("switching to grid settings")

		# restore ac input type based on value when last on grid
		gridAcInputType = self.DbusSettings['gridInputType']
		if gridAcInputType not in (1, 3):
			logging.warning ("saved grid type was not 'grid' or 'shore' - changing to 'grid'")
			gridAcInputType = 1
		if self.acInputTypePath is not None:
			self.setDbusValue (dbusSettingsService, self.acInputTypePath, gridAcInputType)

		if self.vebusService is None:
			logging.info ("switching to grid but Multi/Quatro off line and NOT updated")
			return
		self.lastTsChange = self.loopStartTime
		# save current values for restore when switching back to generator
		try:
			self.generatorCurrentLimit = self.vebusCurrentLimit
			self.DbusSettings['generatorCurrentLimit'] = self.generatorCurrentLimit
		except:
			logging.error ("dbus error generator AC input current limit not saved when switching to grid")
		if self.currentLimitIsAdjustable:
			self.vebusCurrentLimit = self.gridCurrentLimit
			self.setDbusValue (self.vebusService, vebusCurrentLimitPath, self.vebusCurrentLimit)
		else:
			logging.warning ("Input current limit not adjustable - not changed when switching to grid")

	def transferToGenerator (self):
		logging.info ("switching to generator settings")

		# save current input type for transfer back to grid
		inputType = self.acInputType
		# grid input type can only be either 1 (grid) or 3 (shore)
		#	patch this up to prevent issues later
		if inputType not in (1, 3):
			logging.warning ("grid input type can not be generator - setting to grid")
			inputType = 1
		try:
			self.DbusSettings['gridInputType'] = inputType
		except:
			logging.error ("dbus error AC input type not saved when switching to generator")

		if self.vebusService is None:
			logging.info ("switching to generator but Multi/Quatro off line and NOT updated")
			return
		self.lastTsChange = self.loopStartTime
		# save current values for restore when switching back to grid
		try:
			self.gridCurrentLimit = self.vebusCurrentLimit
			self.DbusSettings['gridCurrentLimit'] = self.gridCurrentLimit
		except:
			logging.error ("dbus error AC input current limit not saved when switching to generator")

		# input type is always 2 for generator
		if self.acInputTypePath is not None:
			self.setDbusValue (dbusSettingsService, self.acInputTypePath, 2)
		if self.currentLimitIsAdjustable:
			self.vebusCurrentLimit = self.generatorCurrentLimit
			self.setDbusValue (self.vebusService, vebusCurrentLimitPath, self.vebusCurrentLimit)
		else:
			logging.warning ("Input current limit not adjustable - not changed when switching to generator")


	def background (self):

		self.loopStartTime = time.time()

		self.updateDigitalInput ()
		self.updateGenset ()
		self.updateVebus ()
		# update local copies and persistant storage, vebus PRIOR to making any ts changes
		self.updateCurrentLimits ()

		currentMode = self.DbusSettings['tsMode']
		onGenerator = False
		# on mode change restart
		if currentMode != self.transferSwitchMode:
			logChange = True
			self.transferSwitchMode = currentMode
		else:
			logChange = False

		# transfer switch using digital input for control
		if currentMode == 1:
			if self.digInAvailChanged:
				logChange = True
			if self.digitalInputService is None:
				self.tsActive = False
				if logChange:
					logging.warning ("No digital input to control transfer switch")
			else:
				self.tsActive = True
				if logChange:
					logging.info ("Using digital input")
				if self.digitalInputOnGenerator:
					onGenerator = True
				else:
					onGenerator = False
		# using generator is running state
		elif currentMode == 2:
			if self.genAvailChanged:
				logChange = True
			if not self.generatorIsRunningValid:
				self.tsActive = False
				if logChange:
					logging.warning ("No generator to control transfer switch")
			else:
				self.tsActive = True
				if logChange:
					logging.info ("Using generator is running")
				if self.generatorIsRunning:
					onGenerator = True
				else:
					onGenerator = False
		# transfer switch disabled
		else:
			if logChange:
				logging.info ("Transfer switch disabled")
			self.tsActive = False
			onGenerator = False

		if currentMode in (1, 2):
			if self.vebusAvailChanged:
				logChange = True
			if self.vebusService is None:
				self.tsActive = False
				if logChange:
					logging.warning ("Multi/Quattro off-line")
			elif not self.tsOnActiveInput:
				self.tsActive = False
				if logChange:
					logging.warning ("Transfer switch not on active input")
			# transfer switch blocked - current limit not adjustable
			elif not self.currentLimitIsAdjustable:
				self.tsActive = False
				if logChange:
					logging.warning ("Multi/Quattro current limit NOT ADJUSTABLE")

		# if ts not active, can't be on generator
		if not self.tsActive:
			onGenerator = False
			if logChange:
				logging.warning ("Transfer switch disabled - forcing 'on grid'")

		# process transfer switch state change
		if onGenerator != self.onGenerator:
			self.onGenerator = onGenerator
			self.lastTsChange = self.loopStartTime
			if onGenerator:
				self.transferToGenerator ()
			else:
				self.transferToGrid ()

		# update main VE.Bus RemoteGeneratorSelected which is used to enable grid charging
		#	if renewable energy is turned on
		#	can't read the value so keep a local copy and write it only if it changes
		if self.onGenerator and self.vebusService is not None and self.tsActive:
			remoteGeneratorSelected = 1
		else:
			remoteGeneratorSelected = 0
		if remoteGeneratorSelected != self.remoteGeneratorSelected and self.vebusService is not None:
			self.setDbusValue (self.vebusService, '/Ac/Control/RemoteGeneratorSelected', remoteGeneratorSelected)
			self.remoteGeneratorSelected = remoteGeneratorSelected

		# update status for Gui
		if not self.tsActive:
			if currentMode == 1 and self.digitalInputService is None:
				self.DbusService['/State'] = "not active - no digital input"
			elif currentMode == 2 and not self.generatorIsRunningValid:
				self.DbusService['/State'] = "not active - no generator"
			elif self.vebusService is None:
				self.DbusService['/State'] = "not active - Multi off-line"
			elif not self.tsOnActiveInput:
				if self.tsOnAc2:
					self.DbusService['/State'] = "not active - AC 2 not active"
				else:
					self.DbusService['/State'] = "not active - AC 1 not active"
			elif not self.currentLimitIsAdjustable:
				self.DbusService['/State'] = "not active - current limit not adj"
			else:
				self.DbusService['/State'] = "not active"
		elif self.onGenerator:
			self.DbusService['/State'] = "on Generator"
		else:
			self.DbusService['/State'] = "on Grid"

		if self.digitalInputService is None:
			self.DbusService['/DigitalInputState'] = "no input"
		elif self.digitalInputOnGenerator:
			self.DbusService['/DigitalInputState'] = "on Generator"
		else:
			self.DbusService['/DigitalInputState'] = "on Grid"
		if not self.generatorIsRunningValid:
			self.DbusService['/GeneratorIsRunningState'] = "no generator"
		elif self.generatorIsRunning:
			self.DbusService['/GeneratorIsRunningState'] = "is running"
		else:
			self.DbusService['/GeneratorIsRunningState'] = "not running"
		self.DbusService['/NumberOfAcInputs'] = self.numberOfAcInputs
		
		# Conflict / resolution:
		#	the Generator digital input sets /Ac/Control/RemoteGeneratorSelected
		#	based its the input's state
		#
		#	ExtTrasnferSwitch.py sets it based on which source is feeding
		#	the main veBus devices's AC input (generator or grid)
		#
		# if transfer switch is not currently active or if there is no main vebusService
		#	/VebusService is set to "" notifying dbus-digitalinputs.py
		#	to use stock behavior (not skipping the main vebus service for the Generator input
		if self.tsActive and self.vebusService is not None:
			self.DbusService['/VebusService'] = self.vebusService
		else:
			self.DbusService['/VebusService'] = ""

		self.vebusAvailChanged = False
		self.digInAvailChanged = False
		self.genAvailChanged = False

		##stopTime = time.time()
		##print ("#### background time %0.3f" % (stopTime - self.loopStartTime))
		return True


	def __init__(self):
		self.theBus = dbus.SystemBus()
		self.onGenerator = False
		self.vebusService = None
		self.numberOfAcInputs = None
		self.currentLimitIsAdjustable = False
		self.vebusCurrentLimit = None
		self.gridCurrentLimit = None
		self.generatorCurrentLimit = None
		self.remoteGeneratorSelected = None
		self.acInputType = None
		self.acInputTypePath = None
		self.activeAcInput = None

		self.tsOnAc2 = False
		self.tsOnActiveInput = False

		self.tsActive = False
		self.vebusAvailChanged = False
		self.digInAvailChanged = False
		self.genAvailChanged = False

		self.digitalInputService = False
		self.digitalInputOnGenerator = False

		self.generatorIsRunningValid = False
		self.generatorIsRunning = False
		
		self.transferSwitchMode = None

		self.loopStartTime = 0
		self.lastTsChange = 0

		# create / attach local settings
		#	these are used to store persistant state when the ts switches to and from generator
		#	so those values can be restored when switching back
		#	Note that the GUI can also change the current limit parameters
		settingsList = {
			'gridCurrentLimit': [ '/Settings/TransferSwitch/GridCurrentLimit', 0.0, 0.0, 100.0 ],
			'generatorCurrentLimit': [ generatorCurrentLimitPath, 0.0, 0.0, 100.0 ],
			'gridInputType': [ gridTypePath, 1, 1, 3 ],
			'tsOnAc2': [ tsOnAc2Path, 0, 0, 0 ],
			'tsMode': [tsModePath, 0, 0, 0 ],
						}
		self.DbusSettings = SettingsDevice(bus=self.theBus, supportedSettings=settingsList,
								timeout = 10, eventCallback=None )

		# grid input type should be either 1 (grid) or 3 (shore)
		#	patch this up to prevent issues later
		if self.DbusSettings['gridInputType'] == 2:
			logging.warning ("grid input type was generator - resetting to grid")
			self.DbusSettings['gridInputType'] = 1

		self.DbusService = VeDbusService ('com.victronenergy.extTransferSwitch', self.theBus, register=False)
		
		self.DbusService.add_mandatory_paths (
							processname = 'ExtTransferSwitch', processversion = 1.0, connection = 'none',
							deviceinstance = 0, productid = 1, productname = 'External Transfer Switch',
							firmwareversion = 1, hardwareversion = 0, connected = 1)
		self.DbusService.add_path ( '/State', "" )
		self.DbusService.add_path ( '/DigitalInputState', "")
		self.DbusService.add_path ( '/GeneratorIsRunningState', "" )
		self.DbusService.add_path ( '/NumberOfAcInputs', 0 )
		# /VebusService used by digital inputs to skip .../RemoteGeneratorSelected control
		self.DbusService.add_path ( '/VebusService', "" )

		self.DbusService.register ()

		# dbus monitor used to cache local values only
		# access is via self.dbusMonitor.get_value and self.dbusMonitor.set_value
		self.dbusMonitor = DbusMonitor (self.DBUS_TREE)

		GLib.timeout_add (1000, self.background)

		return None

def main():

	from dbus.mainloop.glib import DBusGMainLoop

	# set logging level to include info level entries
	logging.basicConfig(level=logging.INFO)

	# Have a mainloop, so we can send/receive asynchronous calls to and from dbus
	DBusGMainLoop(set_as_default=True)

	installedVersion = "(version unknown)"
	versionFile = "/etc/venus/installedVersion-GuiMods"
	if os.path.exists (versionFile):
		try:
			proc = subprocess.Popen (["cat", versionFile], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
		except:
			pass
		else:
			proc.wait()
			# convert from binary to string
			stdout, stderr = proc.communicate ()
			stdout = stdout.decode ().strip ()
			stderr = stderr.decode ().strip ()
			returnCode = proc.returncode
			if proc.returncode == 0:
				installedVersion = stdout

	logging.info (">>>>>>>>>>>>>>>> ExtTransferSwitch starting " + installedVersion + " <<<<<<<<<<<<<<<<")

	ExternalTransferSwitch ()

	GLib.MainLoop().run()

main()
