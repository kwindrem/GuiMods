/////// new menu for all Gui Mods External Transfer Switch

import QtQuick 1.1
import "utils.js" as Utils
import com.victron.velib 1.0

MbPage {
	id: root
	title: qsTr("External Transfer Switch")

	property string servicePrefix: "com.victronenergy.extTransferSwitch"
	property string settingsPrefix: "com.victronenergy.settings"
	VBusItem { id: numberOfInputsItem; bind: Utils.path(servicePrefix, "/NumberOfAcInputs") }
	property int numberOfInputs: numberOfInputsItem.valid ? numberOfInputsItem.value : 0
	VBusItem { id: transferSwitchStateItem; bind: Utils.path(servicePrefix, "/State") }
	property string transferSwitchState: transferSwitchStateItem.valid ? transferSwitchStateItem.value : "?"
	VBusItem { id: vebusServiceItem; bind: Utils.path(servicePrefix, "/VebusService") }
	

	model: VisibleItemModel
    {
		MbItemOptions
		{
			id: mode
			description: qsTr ("Mode")
			bind: Utils.path ( settingsPrefix, "/Settings/TransferSwitch/Mode" )
			possibleValues:
			[
				MbOption { description: "Disabled"; value: 0 },
				MbOption { description: "use Digital input"; value: 1 },
				MbOption { description: "use Generator running state"; value: 2 }
			]
			writeAccessLevel: User.AccessInstaller
		}
		MbItemOptions
		{
			id: extTransferSwitchConnection
			description: qsTr ("External transfer switch connected to ...")
			bind: Utils.path ( settingsPrefix, "/Settings/TransferSwitch/TransferSwitchOnAc2" )
			show: numberOfInputs == 2
			possibleValues:
			[
				MbOption {description: qsTr("AC 1 in"); value: 0},
				MbOption {description: qsTr("AC 2 in"); value: 1}
			]
		}
		MbItemValue
		{
			description: qsTr ("Transfer switch state")
			item.bind: Utils.path (servicePrefix, "/State")
		}
		MbItemValue
		{
			description:
			{
				if (mode.value == 1)
					qsTr ("Digital input (in use)")
				else
					qsTr ("Digital input")
			}
			item.bind: Utils.path( servicePrefix, "/DigitalInputState")
		}
		MbItemValue
		{
			description:
			{
				if (mode.value == 2)
					qsTr ("Generator 'is running' (in use)")
				else
					qsTr ("Generator 'is running'")
			}
			item.bind: Utils.path (servicePrefix, "/GeneratorIsRunningState")
		}
		MbSpinBox
		{
			description:
			{
				if (transferSwitchState == "on Grid")
					qsTr("Grid (+ Multi) current limit")
				else
					qsTr("Grid current limit")
			}
			item.bind: Utils.path (settingsPrefix, "/Settings/TransferSwitch/GeneratorCurrentLimit")
			writeAccessLevel: User.AccessInstaller
		}
		MbSpinBox
		{
			description:
			{
				if (transferSwitchState == "on Generator")
					qsTr ("Generator (+ Multi) current limit")
				else
					qsTr ("Generator current limit")
			}
			item.bind: Utils.path (settingsPrefix, "/Settings/TransferSwitch/GridCurrentLimit")
			writeAccessLevel: User.AccessInstaller
		}
		MbItemValue
		{
			description: qsTr ("Multi AC input current limit")
			item.bind: Utils.path (vebusServiceItem.value, "/Ac/ActiveIn/CurrentLimit")
		}
	}
}
